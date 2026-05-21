from flask import render_template, request, redirect, url_for, flash, jsonify, send_file, current_app
from flask_login import login_user, logout_user, login_required, current_user
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
import pandas as pd
import json
import os
import io
from . import db
from .models import User, Student, Teacher, Team, TeamMembership, Course
from .utils import normalize_cgpa, normalize_year

from flask import Blueprint

# create a simple blueprint (optional but good practice)
main = Blueprint('main', __name__)

# ---- Helpers: course ingestion, normalization, recommendations ----

CANONICAL_COURSE_COLUMNS = {
    'title': 'Title',
    'url': 'URL',
    'shortintro': 'Short Intro',
    'category': 'Category',
    'subcategory': 'Sub-Category',
    'coursetype': 'Course Type',
    'language': 'Language',
    'subtitlelanguages': 'Subtitle Languages',
    'skills': 'Skills',
    'instructors': 'Instructors',
    'rating': 'Rating',
    'numberofviewers': 'Number of viewers',
    'duration': 'Duration',
    'site': 'Site',
}

def _normalize_key(s: str) -> str:
    s = str(s).strip().lower()
    # Drop anything before a colon (e.g., "Subtitles: Skills")
    if ':' in s:
        s = s.split(':', 1)[1]
    # Remove spaces and non-alphanumerics
    return ''.join(ch for ch in s if ch.isalnum())

def normalize_course_headers(df: pd.DataFrame) -> pd.DataFrame:
    mapping = {}
    for col in df.columns:
        key = _normalize_key(col)
        # Direct match
        if key in CANONICAL_COURSE_COLUMNS:
            mapping[col] = CANONICAL_COURSE_COLUMNS[key]
            continue
        # Fuzzy: try to map common variants
        if key.startswith('subtitle') and 'language' in key:
            mapping[col] = CANONICAL_COURSE_COLUMNS['subtitlelanguages']
        elif key in ('subcat', 'subcategory', 'subcategories'):
            mapping[col] = CANONICAL_COURSE_COLUMNS['subcategory']
        elif key in ('numviewers', 'numberofviews', 'viewers'):
            mapping[col] = CANONICAL_COURSE_COLUMNS['numberofviewers']
        elif key in ('shortintro', 'shortdescription', 'summary'):
            mapping[col] = CANONICAL_COURSE_COLUMNS['shortintro']
        elif key in ('skills', 'skill', 'skillset'):
            mapping[col] = CANONICAL_COURSE_COLUMNS['skills']
        elif key in ('courseurl', 'link'):
            mapping[col] = CANONICAL_COURSE_COLUMNS['url']
        elif key in ('coursetitle', 'name', 'title'):
            mapping[col] = CANONICAL_COURSE_COLUMNS['title']
        elif key in ('level'):
            # ignore level for now
            continue
    if mapping:
        df = df.rename(columns=mapping)
    return df

def parse_course_skills(skills_raw: str | None) -> set[str]:
    if not skills_raw or str(skills_raw).strip() == '':
        return set()
    parts = [p.strip().lower() for p in str(skills_raw).split(',') if p.strip()]
    return set(parts)

def parse_student_skills(student: Student) -> set[str]:
    raw = student.technical_skills_raw or ''
    return set(p.strip().lower() for p in str(raw).split(',') if p.strip())

def recommend_and_fill_skill_gaps_for_all(students: list[Student], top_n: int = 5) -> None:
    courses = Course.query.all()
    # Precompute course skill sets
    course_skill_map = {c.id: parse_course_skills(c.skills) for c in courses}
    for s in students:
        student_skills = parse_student_skills(s)
        # Filter courses by career plan keyword if present, otherwise consider all
        career_kw = (s.career_plan or '').strip().lower()
        candidate_courses = []
        for c in courses:
            if career_kw and career_kw not in (c.title or '').lower() \
               and career_kw not in (c.category or '').lower() \
               and career_kw not in (c.sub_category or '').lower():
                continue
            course_skills = course_skill_map.get(c.id, set())
            overlap = len(student_skills & course_skills)
            coverage = len(course_skills)
            candidate_courses.append((overlap, coverage, c))
        # Sort by overlap desc, then coverage desc
        candidate_courses.sort(key=lambda t: (t[0], t[1]), reverse=True)
        selected = [c.id for _, __, c in candidate_courses[:top_n]]
        # Compute skill gaps from the best-matching course set
        union_course_skills: set[str] = set()
        for _, __, c in candidate_courses[:top_n]:
            union_course_skills |= course_skill_map.get(c.id, set())
        skill_gaps = sorted(union_course_skills - student_skills)
        s.recommended_courses = ','.join(map(str, selected)) if selected else None
        s.skill_gaps = ', '.join(skill_gaps) if skill_gaps else None
    db.session.commit()

def load_courses_from_uploads_if_present() -> int:
    """Load courses from uploads/courses.(xlsx|csv) if exists. Returns inserted count (0 if none)."""
    try:
        upload_dir = current_app.config.get('UPLOAD_FOLDER') or os.path.join(os.getcwd(), 'uploads')
        candidates = [
            os.path.join(upload_dir, 'courses.xlsx'),
            os.path.join(upload_dir, 'courses.csv'),
        ]
        path = next((p for p in candidates if os.path.exists(p)), None)
        if not path:
            return 0
        if path.endswith('.csv'):
            df = pd.read_csv(path)
        else:
            df = pd.read_excel(path)
        df = normalize_course_headers(df)
        allowed = [
            'Title', 'URL', 'Short Intro', 'Category', 'Sub-Category', 'Course Type', 'Language',
            'Subtitle Languages', 'Skills', 'Instructors', 'Rating', 'Number of viewers', 'Duration', 'Site'
        ]
        keep = [c for c in allowed if c in df.columns]
        if not keep:
            return 0
        df = df[keep].copy()
        inserted = 0
        for _, row in df.iterrows():
            title = str(row.get('Title', '')).strip()
            if not title:
                continue
            if Course.query.filter_by(title=title).first():
                continue
            course = Course(
                title=title,
                url=str(row.get('URL', '') or ''),
                short_intro=str(row.get('Short Intro', '') or ''),
                category=str(row.get('Category', '') or ''),
                sub_category=str(row.get('Sub-Category', '') or ''),
                course_type=str(row.get('Course Type', '') or ''),
                language=str(row.get('Language', '') or ''),
                subtitle_languages=str(row.get('Subtitle Languages', '') or ''),
                skills=str(row.get('Skills', '') or ''),
                instructors=str(row.get('Instructors', '') or ''),
                rating=float(row.get('Rating')) if pd.notna(row.get('Rating')) else None,
                num_viewers=int(row.get('Number of viewers')) if pd.notna(row.get('Number of viewers')) else None,
                duration=str(row.get('Duration', '') or ''),
                site=str(row.get('Site', '') or ''),
            )
            db.session.add(course)
            inserted += 1
        if inserted:
            db.session.commit()
        return inserted
    except Exception:
        # Fail silently; teachers can still upload via UI
        return 0

@main.route('/')
def home():
    if current_user.is_authenticated:
        if current_user.role == 'student':
            return redirect(url_for('main.student_dashboard'))
        elif current_user.role == 'teacher':
            return redirect(url_for('main.teacher_dashboard'))
    return render_template('index.html')

@main.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        email_or_roll = request.form.get('email')
        password = request.form.get('password')
        
        # Try to find user by email first (for teachers)
        user = User.query.filter_by(email=email_or_roll).first()
        
        # If not found by email, try to find student by roll number
        if not user:
            student = Student.query.filter_by(roll=email_or_roll).first()
            if student:
                user = student.user
        
        if user and check_password_hash(user.password_hash, password):
            login_user(user)
            flash('Login successful!', 'success')
            next_page = request.args.get('next')
            if next_page:
                return redirect(next_page)
            return redirect(url_for('main.home'))
        else:
            flash('Invalid email/roll number or password', 'error')
    
    return render_template('login.html')

@main.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == 'POST':
        email = request.form.get('email')
        password = request.form.get('password')
        name = request.form.get('name')
        role = request.form.get('role')
        
        # Only allow teacher registration
        if role != 'teacher':
            flash('Only teachers can register here. Students are created by teachers.', 'error')
            return render_template('register.html')
        
        # Check if user already exists
        if User.query.filter_by(email=email).first():
            flash('Email already registered', 'error')
            return render_template('register.html')
        
        # Create new teacher user
        user = User(
            email=email,
            password_hash=generate_password_hash(password),
            name=name,
            role='teacher'
        )
        db.session.add(user)
        db.session.flush()
        
        # Create teacher profile
        teacher = Teacher(user_id=user.id)
        db.session.add(teacher)
        
        db.session.commit()
        flash('Registration successful! Please log in.', 'success')
        return redirect(url_for('main.login'))
    
    return render_template('register.html')

@main.route('/logout')
@login_required
def logout():
    logout_user()
    flash('You have been logged out', 'info')
    return redirect(url_for('main.home'))

@main.route('/student-dashboard')
@login_required
def student_dashboard():
    if current_user.role != 'student':
        flash('Access denied', 'error')
        return redirect(url_for('main.home'))
    
    # Load courses from uploads if present
    try:
        load_courses_from_uploads_if_present()
    except Exception:
        pass
    
    student = Student.query.filter_by(user_id=current_user.id).first()
    teams = []
    team_members = {}  # Dictionary to store team members for each team
    
    if student:
        memberships = TeamMembership.query.filter_by(student_id=student.id).all()
        teams = [membership.team for membership in memberships]
        
        # Get team members for each team
        for team in teams:
            members = TeamMembership.query.filter_by(team_id=team.id).all()
            team_members[team.id] = [Student.query.get(m.student_id) for m in members]
            team_members[team.id] = [s for s in team_members[team.id] if s]  # Filter None
    
    # Get recommended courses based on career plan and technical skills
    recommended_courses = []
    if student:
        from .utils import recommend_courses_for_student
        recommended_courses = recommend_courses_for_student(student, top_n=12)
    
    return render_template('student_dashboard.html', 
                         student=student, 
                         teams=teams, 
                         team_members=team_members,
                         recommended_courses=recommended_courses)

@main.route('/teacher-dashboard')
@login_required
def teacher_dashboard():
    if current_user.role != 'teacher':
        flash('Access denied', 'error')
        return redirect(url_for('main.home'))
    
    # Opportunistically load courses from uploads once teacher visits dashboard
    try:
        load_courses_from_uploads_if_present()
    except Exception:
        pass

    teacher = Teacher.query.filter_by(user_id=current_user.id).first()
    teams = Team.query.filter_by(created_by_teacher_id=teacher.id).all() if teacher else []
    students = Student.query.all()
    
    # Get detailed team information with members
    team_details = []
    for team in teams:
        members = TeamMembership.query.filter_by(team_id=team.id).all()
        member_students = []
        for m in members:
            student = Student.query.get(m.student_id)
            if student:
                member_students.append({
                    'student': student,
                    'user': student.user,
                    'membership_id': m.id
                })
        team_details.append({
            'team': team,
            'members': member_students
        })
    
    return render_template('teacher_dashboard.html', 
                         teacher=teacher, 
                         teams=teams, 
                         students=students,
                         team_details=team_details)

@main.route('/create-team', methods=['POST'])
@login_required
def create_team():
    if current_user.role != 'teacher':
        flash('Access denied', 'error')
        return redirect(url_for('main.home'))
    
    team_name = request.form.get('team_name')
    if not team_name:
        flash('Team name is required', 'error')
        return redirect(url_for('main.teacher_dashboard'))
    
    teacher = Teacher.query.filter_by(user_id=current_user.id).first()
    if not teacher:
        flash('Teacher profile not found', 'error')
        return redirect(url_for('main.teacher_dashboard'))
    
    # Check if team name already exists
    if Team.query.filter_by(name=team_name).first():
        flash('Team name already exists', 'error')
        return redirect(url_for('main.teacher_dashboard'))
    
    team = Team(name=team_name, created_by_teacher_id=teacher.id)
    db.session.add(team)
    db.session.commit()
    
    flash(f'Team "{team_name}" created successfully!', 'success')
    return redirect(url_for('main.teacher_dashboard'))

@main.route('/api/students')
@login_required
def api_students():
    if current_user.role != 'teacher':
        return jsonify({'error': 'Access denied'}), 403
    
    students = Student.query.all()
    return jsonify([{
        'id': s.id,
        'name': s.user.name,
        'email': s.user.email,
        'year_of_study': s.year_of_study,
        'cgpa': s.cgpa,
        'technical_skills': s.technical_skills_raw
    } for s in students])

# CSV Upload for Students
@main.route('/upload-students', methods=['GET', 'POST'])
@login_required
def upload_students():
    if current_user.role != 'teacher':
        flash('Access denied', 'error')
        return redirect(url_for('main.home'))
    
    if request.method == 'POST':
        if 'file' not in request.files:
            flash('No file selected', 'error')
            return redirect(request.url)
        
        file = request.files['file']
        if file.filename == '':
            flash('No file selected', 'error')
            return redirect(request.url)
        
        if file and (file.filename.endswith('.csv') or file.filename.endswith('.xlsx')):
            try:
                # Read file (CSV or Excel)
                if file.filename.endswith('.csv'):
                    df = pd.read_csv(file)
                else:
                    df = pd.read_excel(file)
                
                # Required columns with fuzzy matching
                required_columns = ['Roll Number', 'Name', 'Year Of Study', 'Technical Skills', 'Communication', 'Team work', 'Leadership', 'Career Plan', 'Experiences', 'CGPA']
                
                # Create column mapping with fuzzy matching
                column_mapping = {}
                available_columns = list(df.columns)
                
                for required_col in required_columns:
                    # Try exact match first
                    if required_col in available_columns:
                        column_mapping[required_col] = required_col
                        continue
                    
                    # Fuzzy match - compare all letters and find best match
                    required_clean = ''.join(c.lower() for c in required_col if c.isalnum())
                    best_match = None
                    best_score = 0
                    
                    for available_col in available_columns:
                        available_clean = ''.join(c.lower() for c in available_col if c.isalnum())
                        
                        # Calculate multiple similarity scores
                        scores = []
                        
                        # 1. Substring match (either direction)
                        if required_clean in available_clean or available_clean in required_clean:
                            scores.append(0.9)
                        
                        # 2. Character overlap ratio
                        common_chars = set(required_clean) & set(available_clean)
                        if common_chars:
                            overlap_ratio = len(common_chars) / max(len(set(required_clean)), len(set(available_clean)))
                            scores.append(overlap_ratio)
                        
                        # 3. Length similarity
                        length_ratio = min(len(required_clean), len(available_clean)) / max(len(required_clean), len(available_clean))
                        scores.append(length_ratio * 0.5)
                        
                        # 4. Keyword matching for specific fields
                        if required_col == 'Year Of Study':
                            keywords = ['year', 'study', 'level', 'grade', 'class', 'semester']
                            if any(kw in available_clean for kw in keywords):
                                scores.append(0.8)
                        elif required_col == 'Technical Skills':
                            keywords = ['technical', 'skills', 'skill', 'tech', 'programming', 'coding']
                            if any(kw in available_clean for kw in keywords):
                                scores.append(0.8)
                        elif required_col == 'Communication':
                            keywords = ['communication', 'comm', 'communicate', 'speaking', 'presentation']
                            if any(kw in available_clean for kw in keywords):
                                scores.append(0.8)
                        elif required_col == 'Team work':
                            keywords = ['team', 'work', 'teamwork', 'collaboration', 'group']
                            if any(kw in available_clean for kw in keywords):
                                scores.append(0.8)
                        elif required_col == 'Leadership':
                            keywords = ['leadership', 'lead', 'leader', 'management', 'initiative']
                            if any(kw in available_clean for kw in keywords):
                                scores.append(0.8)
                        elif required_col == 'Career Plan':
                            keywords = ['career', 'plan', 'goal', 'objective', 'planning', 'future', 'ambition']
                            if any(kw in available_clean for kw in keywords):
                                scores.append(0.8)
                        elif required_col == 'Experiences':
                            keywords = ['experience', 'exp', 'background', 'history', 'past', 'previous']
                            if any(kw in available_clean for kw in keywords):
                                scores.append(0.8)
                        elif required_col == 'CGPA':
                            keywords = ['cgpa', 'gpa', 'grade', 'marks', 'score', 'point', 'average']
                            if any(kw in available_clean for kw in keywords):
                                scores.append(0.8)
                        
                        # Take the best score
                        final_score = max(scores) if scores else 0
                        
                        if final_score > best_score:
                            best_score = final_score
                            best_match = available_col
                    
                    # Lower threshold for more flexible matching
                    if best_match and best_score >= 0.3:  # Much lower threshold
                        column_mapping[required_col] = best_match
                    else:
                        column_mapping[required_col] = None
                
                # Check for missing columns
                missing_columns = [col for col, mapped in column_mapping.items() if mapped is None]
                if missing_columns:
                    flash(f'Could not find matching columns for: {", ".join(missing_columns)}', 'error')
                    return render_template('upload_students.html')
                
                # Show column mapping to user
                mapping_info = [f"{req} → {mapped}" for req, mapped in column_mapping.items()]
                flash(f'✅ Column mapping successful: {"; ".join(mapping_info)}', 'info')
                
                # Process and save students
                processed_count = 0
                default_password = 'student123'  # Default password for all students
                
                for _, row in df.iterrows():
                    # Use mapped column names
                    name = str(row.get(column_mapping['Name'], '')).strip()
                    roll_number = str(row.get(column_mapping['Roll Number'], '')).strip()
                    
                    if not name or name.lower() == 'nan' or not roll_number or roll_number.lower() == 'nan':
                        continue
                    
                    # Check if roll number already exists
                    existing_student = Student.query.filter_by(roll=roll_number).first()
                    if existing_student:
                        continue  # Skip if roll number already exists
                    
                    # Create user with roll number as email (for uniqueness)
                    email = f"{roll_number}@student.local"
                    user = User(
                        email=email,
                        password_hash=generate_password_hash(default_password),
                        name=name,
                        role='student'
                    )
                    db.session.add(user)
                    db.session.flush()
                    
                    # Create student profile
                    student = Student(user_id=user.id, roll=roll_number)
                    db.session.add(student)
                    
                    # Process data using mapped columns
                    student.year_of_study = normalize_year(row.get(column_mapping['Year Of Study']))
                    student.cgpa = normalize_cgpa(row.get(column_mapping['CGPA']))
                    # Process technical skills - handle nil/No/no as empty
                    tech_skills_raw = row.get(column_mapping['Technical Skills'], '')
                    if pd.notna(tech_skills_raw):
                        tech_skills_str = str(tech_skills_raw).strip().lower()
                        if tech_skills_str in ['nil', 'no', 'none', 'n/a', 'na', '']:
                            student.technical_skills_raw = 'nil'
                        else:
                            student.technical_skills_raw = str(tech_skills_raw)
                    else:
                        student.technical_skills_raw = 'nil'
                    
                    # Process skills (beginner=1, intermediate=2, advanced=3)
                    def process_skill(skill_value):
                        if pd.isna(skill_value):
                            return 0
                        skill_str = str(skill_value).strip().lower()
                        # Handle nil/Nil/No/no as 0
                        if skill_str in ['nil', 'no', 'none', 'n/a', 'na']:
                            return 0
                        if skill_str == 'beginner':
                            return 1
                        elif skill_str == 'intermediate':
                            return 2
                        elif skill_str == 'advanced':
                            return 3
                        else:
                            return 0
                    
                    student.comm = process_skill(row.get(column_mapping['Communication']))
                    student.teamwork = process_skill(row.get(column_mapping['Team work']))
                    student.leadership = process_skill(row.get(column_mapping['Leadership']))
                    # Process career plan - handle nil/No/no as empty
                    career_plan_raw = row.get(column_mapping['Career Plan'], '')
                    if pd.notna(career_plan_raw):
                        career_plan_str = str(career_plan_raw).strip().lower()
                        if career_plan_str in ['nil', 'no', 'none', 'n/a', 'na', '']:
                            student.career_plan = ''
                        else:
                            student.career_plan = str(career_plan_raw)
                    else:
                        student.career_plan = ''
                    
                    # Process experiences - handle nil/No/no as empty
                    experiences_raw = row.get(column_mapping['Experiences'], '')
                    if pd.notna(experiences_raw):
                        experiences_str = str(experiences_raw).strip().lower()
                        if experiences_str in ['nil', 'no', 'none', 'n/a', 'na', '']:
                            student.experiences = ''
                        else:
                            student.experiences = str(experiences_raw)
                    else:
                        student.experiences = ''
                    
                    processed_count += 1
                
                db.session.commit()

                # After ingest, compute recommendations/skill gaps and auto-form teams
                all_students = Student.query.all()
                recommend_and_fill_skill_gaps_for_all(all_students)
                
                # Auto-form teams after processing students
                teacher = Teacher.query.filter_by(user_id=current_user.id).first()
                if teacher and len(all_students) >= 3:
                    # Clear existing teams created by this teacher
                    existing_teams = Team.query.filter_by(created_by_teacher_id=teacher.id).all()
                    for team in existing_teams:
                        TeamMembership.query.filter_by(team_id=team.id).delete()
                        db.session.delete(team)
                    
                    # Team formation algorithm based on skills and CGPA
                    students_data = []
                    for student in all_students:
                        total_skills = student.comm + student.teamwork + student.leadership
                        students_data.append({
                            'student': student,
                            'total_skills': total_skills,
                            'cgpa': student.cgpa,
                            'year': student.year_of_study
                        })
                    
                    # Sort by total skills and CGPA
                    students_data.sort(key=lambda x: (x['total_skills'], x['cgpa']), reverse=True)
                    
                    # Form balanced teams
                    team_size = 3
                    num_teams = len(students_data) // team_size
                    if len(students_data) % team_size != 0:
                        num_teams += 1
                    
                    teams = []
                    for i in range(num_teams):
                        team = Team(name=f"Team-{i+1}", created_by_teacher_id=teacher.id)
                        db.session.add(team)
                        db.session.flush()
                        teams.append(team)
                    
                    # Distribute students to teams
                    for i, student_data in enumerate(students_data):
                        team_index = i % num_teams
                        membership = TeamMembership(
                            team_id=teams[team_index].id,
                            student_id=student_data['student'].id
                        )
                        db.session.add(membership)
                    
                    db.session.commit()
                    flash(f'🎉 SUCCESS! Processed {processed_count} students, computed skill gaps & recommendations, and formed {num_teams} teams! Students can now login with their roll number and password "student123"', 'success')
                else:
                    flash(f'✅ Processed {processed_count} students and computed skill gaps & recommendations! (Need at least 3 students to form teams)', 'success')
                
                return redirect(url_for('main.teacher_dashboard'))
                
            except Exception as e:
                db.session.rollback()
                flash(f'Error processing file: {str(e)}', 'error')
                return render_template('upload_students.html')
        else:
            flash('Please upload a CSV or Excel file', 'error')
    
    return render_template('upload_students.html')

# Course Upload for Teachers
@main.route('/upload-courses', methods=['GET', 'POST'])
@login_required
def upload_courses():
    if current_user.role != 'teacher':
        flash('Access denied', 'error')
        return redirect(url_for('main.home'))
    
    if request.method == 'POST':
        if 'file' not in request.files:
            flash('No file selected', 'error')
            return redirect(request.url)
        
        file = request.files['file']
        if file.filename == '':
            flash('No file selected', 'error')
            return redirect(request.url)
        
        if file and (file.filename.endswith('.csv') or file.filename.endswith('.xlsx')):
            try:
                # Read file
                if file.filename.endswith('.csv'):
                    df = pd.read_csv(file)
                else:
                    df = pd.read_excel(file)
                
                # Allowed columns
                allowed_columns = [
                    'Title', 'URL', 'Short Intro', 'Category', 'Sub-Category', 
                    'Course Type', 'Language', 'Subtitle Languages', 'Skills', 
                    'Instructors', 'Rating', 'Number of viewers', 'Duration', 'Site'
                ]
                
                # Keep only allowed columns
                df = df[[col for col in allowed_columns if col in df.columns]]
                
                # Process and save courses
                processed_count = 0
                for _, row in df.iterrows():
                    title = str(row.get('Title', '')).strip()
                    if not title or title.lower() == 'nan':
                        continue
                    
                    # Check if course already exists
                    existing = Course.query.filter_by(title=title).first()
                    if existing:
                        continue
                    
                    course = Course(
                        title=title,
                        url=str(row.get('URL', '')) if pd.notna(row.get('URL')) else '',
                        short_intro=str(row.get('Short Intro', '')) if pd.notna(row.get('Short Intro')) else '',
                        category=str(row.get('Category', '')) if pd.notna(row.get('Category')) else '',
                        sub_category=str(row.get('Sub-Category', '')) if pd.notna(row.get('Sub-Category')) else '',
                        course_type=str(row.get('Course Type', '')) if pd.notna(row.get('Course Type')) else '',
                        language=str(row.get('Language', '')) if pd.notna(row.get('Language')) else '',
                        subtitle_languages=str(row.get('Subtitle Languages', '')) if pd.notna(row.get('Subtitle Languages')) else '',
                        skills=str(row.get('Skills', '')) if pd.notna(row.get('Skills')) else '',
                        instructors=str(row.get('Instructors', '')) if pd.notna(row.get('Instructors')) else '',
                        rating=float(row.get('Rating', 0)) if pd.notna(row.get('Rating')) else None,
                        num_viewers=int(row.get('Number of viewers', 0)) if pd.notna(row.get('Number of viewers')) else None,
                        duration=str(row.get('Duration', '')) if pd.notna(row.get('Duration')) else '',
                        site=str(row.get('Site', '')) if pd.notna(row.get('Site')) else ''
                    )
                    db.session.add(course)
                    processed_count += 1
                
                db.session.commit()
                flash(f'Successfully processed {processed_count} courses!', 'success')
                return redirect(url_for('main.teacher_dashboard'))
                
            except Exception as e:
                db.session.rollback()
                flash(f'Error processing file: {str(e)}', 'error')
                return render_template('upload_courses.html')
        else:
            flash('Please upload a CSV or Excel file', 'error')
    
    return render_template('upload_courses.html')

# Team Formation Algorithm
@main.route('/form-teams', methods=['POST'])
@login_required
def form_teams():
    if current_user.role != 'teacher':
        flash('Access denied', 'error')
        return redirect(url_for('main.home'))
    
    teacher = Teacher.query.filter_by(user_id=current_user.id).first()
    if not teacher:
        flash('Teacher profile not found', 'error')
        return redirect(url_for('main.teacher_dashboard'))
    
    # Get all students
    students = Student.query.all()
    if len(students) < 3:
        flash('Need at least 3 students to form teams', 'error')
        return redirect(url_for('main.teacher_dashboard'))
    
    # Clear existing teams created by this teacher
    existing_teams = Team.query.filter_by(created_by_teacher_id=teacher.id).all()
    for team in existing_teams:
        TeamMembership.query.filter_by(team_id=team.id).delete()
        db.session.delete(team)
    
    # Team formation algorithm based on skills and CGPA
    # Group students by skill levels and balance teams
    students_data = []
    for student in students:
        total_skills = student.comm + student.teamwork + student.leadership
        students_data.append({
            'student': student,
            'total_skills': total_skills,
            'cgpa': student.cgpa,
            'year': student.year_of_study
        })
    
    # Sort by total skills and CGPA
    students_data.sort(key=lambda x: (x['total_skills'], x['cgpa']), reverse=True)
    
    # Form balanced teams
    team_size = 3
    num_teams = len(students_data) // team_size
    if len(students_data) % team_size != 0:
        num_teams += 1
    
    teams = []
    for i in range(num_teams):
        team = Team(name=f"Team-{i+1}", created_by_teacher_id=teacher.id)
        db.session.add(team)
        db.session.flush()
        teams.append(team)
    
    # Distribute students to teams
    for i, student_data in enumerate(students_data):
        team_index = i % num_teams
        membership = TeamMembership(
            team_id=teams[team_index].id,
            student_id=student_data['student'].id
        )
        db.session.add(membership)
    
    db.session.commit()
    flash(f'Successfully formed {num_teams} teams!', 'success')
    return redirect(url_for('main.teacher_dashboard'))

# Edit Student Profile
@main.route('/edit-student-profile', methods=['GET', 'POST'])
@login_required
def edit_student_profile():
    if current_user.role != 'student':
        flash('Access denied', 'error')
        return redirect(url_for('main.home'))
    
    student = Student.query.filter_by(user_id=current_user.id).first()
    if not student:
        flash('Student profile not found', 'error')
        return redirect(url_for('main.home'))
    
    if request.method == 'POST':
        # Update student profile
        student.year_of_study = normalize_year(request.form.get('year_of_study', 0))
        student.cgpa = normalize_cgpa(request.form.get('cgpa', 0.0))
        student.technical_skills_raw = request.form.get('technical_skills', '')
        student.comm = int(request.form.get('comm', 0))
        student.teamwork = int(request.form.get('teamwork', 0))
        student.leadership = int(request.form.get('leadership', 0))
        student.career_plan = request.form.get('career_plan', '')
        student.experiences = request.form.get('experiences', '')
        
        # Update user name
        current_user.name = request.form.get('name', current_user.name)
        
        # Handle password change
        current_password = request.form.get('current_password')
        new_password = request.form.get('new_password')
        confirm_password = request.form.get('confirm_password')
        
        if current_password and new_password and confirm_password:
            if new_password != confirm_password:
                flash('New passwords do not match', 'error')
                return render_template('edit_student_profile.html', student=student)
            
            if not check_password_hash(current_user.password_hash, current_password):
                flash('Current password is incorrect', 'error')
                return render_template('edit_student_profile.html', student=student)
            
            current_user.password_hash = generate_password_hash(new_password)
            flash('Password changed successfully!', 'success')
        
        db.session.commit()
        flash('Profile updated successfully! Your course recommendations have been refreshed.', 'success')
        return redirect(url_for('main.student_dashboard'))
    
    return render_template('edit_student_profile.html', student=student)

# Edit Teacher Profile
@main.route('/edit-teacher-profile', methods=['GET', 'POST'])
@login_required
def edit_teacher_profile():
    if current_user.role != 'teacher':
        flash('Access denied', 'error')
        return redirect(url_for('main.home'))
    
    teacher = Teacher.query.filter_by(user_id=current_user.id).first()
    if not teacher:
        flash('Teacher profile not found', 'error')
        return redirect(url_for('main.home'))
    
    if request.method == 'POST':
        # Update teacher profile
        teacher.department = request.form.get('department', '')
        teacher.bio = request.form.get('bio', '')
        
        # Update user name
        current_user.name = request.form.get('name', current_user.name)
        
        # Handle password change
        current_password = request.form.get('current_password')
        new_password = request.form.get('new_password')
        confirm_password = request.form.get('confirm_password')
        
        if current_password and new_password and confirm_password:
            if new_password != confirm_password:
                flash('New passwords do not match', 'error')
                return render_template('edit_teacher_profile.html', teacher=teacher)
            
            if not check_password_hash(current_user.password_hash, current_password):
                flash('Current password is incorrect', 'error')
                return render_template('edit_teacher_profile.html', teacher=teacher)
            
            current_user.password_hash = generate_password_hash(new_password)
            flash('Password changed successfully!', 'success')
        
        db.session.commit()
        flash('Profile updated successfully!', 'success')
        return redirect(url_for('main.teacher_dashboard'))
    
    return render_template('edit_teacher_profile.html', teacher=teacher)

# Print Dashboard
@main.route('/print-dashboard')
@login_required
def print_dashboard():
    if current_user.role != 'teacher':
        flash('Access denied', 'error')
        return redirect(url_for('main.home'))
    
    teacher = Teacher.query.filter_by(user_id=current_user.id).first()
    teams = Team.query.filter_by(created_by_teacher_id=teacher.id).all() if teacher else []
    students = Student.query.all()
    
    return render_template('print_dashboard.html', teacher=teacher, teams=teams, students=students)

# Reports
@main.route('/reports')
@login_required
def reports():
    if current_user.role != 'teacher':
        flash('Access denied', 'error')
        return redirect(url_for('main.home'))
    
    teacher = Teacher.query.filter_by(user_id=current_user.id).first()
    teams = Team.query.filter_by(created_by_teacher_id=teacher.id).all() if teacher else []
    students = Student.query.all()
    courses = Course.query.all()
    
    # Calculate skill distribution
    beginner_count = 0
    intermediate_count = 0
    advanced_count = 0
    
    for student in students:
        total_skills = student.comm + student.teamwork + student.leadership
        if total_skills <= 3:
            beginner_count += 1
        elif total_skills <= 6:
            intermediate_count += 1
        else:
            advanced_count += 1
    
    # Calculate CGPA distribution
    excellent_count = 0
    good_count = 0
    average_count = 0
    below_average_count = 0
    
    for student in students:
        if student.cgpa >= 8.0:
            excellent_count += 1
        elif student.cgpa >= 6.0:
            good_count += 1
        elif student.cgpa >= 4.0:
            average_count += 1
        else:
            below_average_count += 1
    
    # Calculate team statistics
    team_stats = []
    for team in teams:
        members = TeamMembership.query.filter_by(team_id=team.id).all()
        member_students = [Student.query.get(m.student_id) for m in members]
        member_students = [s for s in member_students if s]  # Filter None
        
        if member_students:
            avg_cgpa = sum(s.cgpa for s in member_students) / len(member_students)
            avg_skills = sum(s.comm + s.teamwork + s.leadership for s in member_students) / len(member_students)
            
            # Calculate skill balance (standard deviation)
            skills_list = [s.comm + s.teamwork + s.leadership for s in member_students]
            if len(skills_list) > 1:
                mean_skill = sum(skills_list) / len(skills_list)
                variance = sum((x - mean_skill) ** 2 for x in skills_list) / len(skills_list)
                std_dev = variance ** 0.5
                skill_balance = "Balanced" if std_dev < 2 else "Unbalanced"
            else:
                skill_balance = "N/A"
        else:
            avg_cgpa = 0
            avg_skills = 0
            skill_balance = "N/A"
        
        team_stats.append({
            'team': team,
            'members': member_students,
            'member_count': len(member_students),
            'avg_cgpa': round(avg_cgpa, 2),
            'avg_skills': round(avg_skills, 2),
            'skill_balance': skill_balance
        })
    
    return render_template('reports.html', 
                         teacher=teacher, 
                         teams=teams, 
                         students=students, 
                         courses=courses,
                         beginner_count=beginner_count,
                         intermediate_count=intermediate_count,
                         advanced_count=advanced_count,
                         excellent_count=excellent_count,
                         good_count=good_count,
                         average_count=average_count,
                         below_average_count=below_average_count,
                         team_stats=team_stats)

# Edit Team Name
@main.route('/edit-team/<int:team_id>', methods=['POST'])
@login_required
def edit_team_name(team_id):
    if current_user.role != 'teacher':
        flash('Access denied', 'error')
        return redirect(url_for('main.home'))
    
    teacher = Teacher.query.filter_by(user_id=current_user.id).first()
    team = Team.query.get_or_404(team_id)
    
    # Verify teacher owns this team
    if team.created_by_teacher_id != teacher.id:
        flash('Access denied', 'error')
        return redirect(url_for('main.teacher_dashboard'))
    
    new_name = request.form.get('team_name')
    if new_name:
        team.name = new_name
        db.session.commit()
        flash(f'Team name updated to "{new_name}"', 'success')
    
    return redirect(url_for('main.teacher_dashboard'))

# Remove Student from Team
@main.route('/remove-from-team/<int:membership_id>', methods=['POST'])
@login_required
def remove_from_team(membership_id):
    if current_user.role != 'teacher':
        flash('Access denied', 'error')
        return redirect(url_for('main.home'))
    
    teacher = Teacher.query.filter_by(user_id=current_user.id).first()
    membership = TeamMembership.query.get_or_404(membership_id)
    team = Team.query.get(membership.team_id)
    
    # Verify teacher owns this team
    if team.created_by_teacher_id != teacher.id:
        flash('Access denied', 'error')
        return redirect(url_for('main.teacher_dashboard'))
    
    student = Student.query.get(membership.student_id)
    student_name = student.user.name if student and student.user else "Student"
    
    db.session.delete(membership)
    db.session.commit()
    flash(f'{student_name} removed from {team.name}', 'success')
    
    return redirect(url_for('main.teacher_dashboard'))

# Add Student to Team
@main.route('/add-to-team/<int:team_id>', methods=['POST'])
@login_required
def add_to_team(team_id):
    if current_user.role != 'teacher':
        flash('Access denied', 'error')
        return redirect(url_for('main.home'))
    
    teacher = Teacher.query.filter_by(user_id=current_user.id).first()
    team = Team.query.get_or_404(team_id)
    
    # Verify teacher owns this team
    if team.created_by_teacher_id != teacher.id:
        flash('Access denied', 'error')
        return redirect(url_for('main.teacher_dashboard'))
    
    student_id = request.form.get('student_id')
    if not student_id:
        flash('Please select a student', 'error')
        return redirect(url_for('main.teacher_dashboard'))
    
    # Check if student is already in this team
    existing = TeamMembership.query.filter_by(team_id=team_id, student_id=student_id).first()
    if existing:
        flash('Student is already in this team', 'warning')
        return redirect(url_for('main.teacher_dashboard'))
    
    membership = TeamMembership(team_id=team_id, student_id=student_id)
    db.session.add(membership)
    db.session.commit()
    
    student = Student.query.get(student_id)
    student_name = student.user.name if student and student.user else "Student"
    flash(f'{student_name} added to {team.name}', 'success')
    
    return redirect(url_for('main.teacher_dashboard'))

# Delete Team
@main.route('/delete-team/<int:team_id>', methods=['POST'])
@login_required
def delete_team(team_id):
    if current_user.role != 'teacher':
        flash('Access denied', 'error')
        return redirect(url_for('main.home'))
    
    teacher = Teacher.query.filter_by(user_id=current_user.id).first()
    team = Team.query.get_or_404(team_id)
    
    # Verify teacher owns this team
    if team.created_by_teacher_id != teacher.id:
        flash('Access denied', 'error')
        return redirect(url_for('main.teacher_dashboard'))
    
    team_name = team.name
    TeamMembership.query.filter_by(team_id=team_id).delete()
    db.session.delete(team)
    db.session.commit()
    
    flash(f'Team "{team_name}" deleted successfully', 'success')
    return redirect(url_for('main.teacher_dashboard'))
