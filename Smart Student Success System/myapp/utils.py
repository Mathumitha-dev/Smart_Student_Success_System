from __future__ import annotations
from typing import List, Dict, Tuple
import math
import numpy as np
import pandas as pd
from sklearn.cluster import KMeans
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity
from .models import Student, Course, Team, TeamMembership
from . import db

SKILL_LEVEL_MAP = {
    "beginner": 1,
    "intermediate": 2,
    "advanced": 3,
}

REQUIRED_STUDENT_COLUMNS = [
    "Name",
    "Year Of Study",
    "Technical Skills",
    "Communication",
    "Team work",
    "Leadership",
    "Career Plan",
    "Experiences",
    "CGPA",
]

ALLOWED_COURSE_COLUMNS = [
    "Title",
    "URL",
    "Short Intro",
    "Category",
    "Sub-Category",
    "Course Type",
    "Language",
    "Subtitle Languages",
    "Skills",
    "Instructors",
    "Rating",
    "Number of viewers",
    "Duration",
    "Site",
]


def normalize_skill_level(value: str | int | float | None) -> int:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return 0
    if isinstance(value, (int, float)):
        v = int(value)
        return v if v in (0, 1, 2, 3) else 0
    v = str(value).strip().lower()
    return SKILL_LEVEL_MAP.get(v, 0)


def normalize_cgpa(value: str | int | float | None) -> float:
    """
    Convert CGPA value to float.
    Handles empty, nil, no values as 0.
    Returns the numeric value as float.
    """
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return 0.0
    
    # If already numeric, return as float
    if isinstance(value, (int, float)):
        return float(value)
    
    # Convert to string and clean
    v = str(value).strip().lower()
    
    # Handle nil/no/empty values as 0
    if v in ['', 'nil', 'no', 'none', 'n/a', 'na']:
        return 0.0
    
    # Try to parse as numeric
    try:
        return float(v)
    except ValueError:
        return 0.0


def normalize_year(value: str | int | float | None) -> int:
    """
    Convert Year of Study value to int.
    Handles Roman numerals (I, II, III, IV) or Arabic numerals (1, 2, 3, 4).
    Returns the numeric value as int.
    """
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return 0
    
    # If already numeric, return as int
    if isinstance(value, (int, float)):
        return int(value)
    
    # Convert to string and clean
    v = str(value).strip().upper()
    
    # Roman numeral mapping
    roman_map = {
        'I': 1,
        'II': 2,
        'III': 3,
        'IV': 4,
        'V': 5,
        'VI': 6,
        'VII': 7,
        'VIII': 8,
        'IX': 9,
        'X': 10
    }
    
    # Check if it's a Roman numeral
    if v in roman_map:
        return roman_map[v]
    
    # Try to parse as numeric
    try:
        return int(float(v))
    except ValueError:
        return 0


def parse_technical_skills(raw: str | None) -> List[str]:
    if not raw:
        return []
    parts = [p.strip().lower() for p in str(raw).split(",") if p.strip()]
    return sorted(set(parts))


def validate_and_prepare_students(df: pd.DataFrame) -> pd.DataFrame:
    missing = [c for c in REQUIRED_STUDENT_COLUMNS if c not in df.columns]
    if missing:
        raise ValueError(f"Missing required columns: {missing}")

    df = df.copy()

    for c in REQUIRED_STUDENT_COLUMNS:
        if c not in df:
            df[c] = None

    # Map skill levels to 0/1/2/3
    df["Communication"] = df["Communication"].apply(normalize_skill_level)
    df["Team work"] = df["Team work"].apply(normalize_skill_level)
    df["Leadership"] = df["Leadership"].apply(normalize_skill_level)

    # Year, CGPA handling
    df["Year Of Study"] = df["Year Of Study"].apply(normalize_year)
    df["CGPA"] = df["CGPA"].apply(normalize_cgpa)

    # Technical skills
    df["Technical Skills"] = df["Technical Skills"].fillna("nil")

    # Fill other missing
    for col in ["Career Plan", "Experiences"]:
        df[col] = df[col].fillna("")

    return df


def upsert_students_from_df(df: pd.DataFrame, teacher_user_id: int | None = None) -> List[int]:
    student_ids: List[int] = []
    for _, row in df.iterrows():
        name = str(row.get("Name", "")).strip() or "Unknown"
        # Create a placeholder user email based on name if needed
        email_like = f"{name.replace(' ', '.').lower()}@example.com"
        from .models import User
        user = User.query.filter_by(email=email_like).first()
        if not user:
            user = User(email=email_like, password_hash="", role="student", name=name)
            db.session.add(user)
            db.session.flush()
        student = Student.query.filter_by(user_id=user.id).first()
        if not student:
            student = Student(user_id=user.id)
            db.session.add(student)
        student.year_of_study = normalize_year(row.get("Year Of Study", 0))
        student.technical_skills_raw = str(row.get("Technical Skills", ""))
        student.comm = int(row.get("Communication", 0) or 0)
        student.teamwork = int(row.get("Team work", 0) or 0)
        student.leadership = int(row.get("Leadership", 0) or 0)
        student.career_plan = str(row.get("Career Plan", ""))
        student.experiences = str(row.get("Experiences", ""))
        student.cgpa = normalize_cgpa(row.get("CGPA", 0.0))
        db.session.flush()
        student_ids.append(student.id)
    db.session.commit()
    return student_ids


def filter_and_ingest_courses(df: pd.DataFrame) -> int:
    # Keep only allowed columns
    keep = [c for c in ALLOWED_COURSE_COLUMNS if c in df.columns]
    df = df[keep].copy()

    # Rename to normalized internal names
    rename = {
        "Title": "title",
        "URL": "url",
        "Short Intro": "short_intro",
        "Category": "category",
        "Sub-Category": "sub_category",
        "Course Type": "course_type",
        "Language": "language",
        "Subtitle Languages": "subtitle_languages",
        "Skills": "skills",
        "Instructors": "instructors",
        "Rating": "rating",
        "Number of viewers": "num_viewers",
        "Duration": "duration",
        "Site": "site",
    }
    df = df.rename(columns=rename)

    # Coerce types
    if "rating" in df:
        df["rating"] = pd.to_numeric(df["rating"], errors="coerce")
    if "num_viewers" in df:
        df["num_viewers"] = pd.to_numeric(df["num_viewers"], errors="coerce").fillna(0).astype(int)

    # Upsert simplistic (no dedupe other than title+url)
    from .models import Course
    inserted = 0
    for _, r in df.iterrows():
        exists = Course.query.filter_by(title=str(r.get("title")), url=str(r.get("url"))).first()
        if not exists:
            course = Course(
                title=str(r.get("title")),
                url=str(r.get("url")),
                short_intro=str(r.get("short_intro")),
                category=str(r.get("category")),
                sub_category=str(r.get("sub_category")),
                course_type=str(r.get("course_type")),
                language=str(r.get("language")),
                subtitle_languages=str(r.get("subtitle_languages")),
                skills=str(r.get("skills")),
                instructors=str(r.get("instructors")),
                rating=float(r.get("rating")) if not pd.isna(r.get("rating")) else None,
                num_viewers=int(r.get("num_viewers")) if not pd.isna(r.get("num_viewers")) else None,
                duration=str(r.get("duration")),
                site=str(r.get("site")),
            )
            db.session.add(course)
            inserted += 1
    db.session.commit()
    return inserted


def compute_student_vectors(students: List[Student]) -> Tuple[np.ndarray, List[str]]:
    # Build text from technical skills and experiences to vectorize
    docs = []
    for s in students:
        skills_text = ",".join(parse_technical_skills(s.technical_skills_raw))
        soft = f"comm{s.comm} team{s.teamwork} lead{s.leadership}"
        docs.append(f"{skills_text} {soft} {s.career_plan or ''}")
    if not docs:
        return np.zeros((0, 1)), []
    vectorizer = TfidfVectorizer()
    X = vectorizer.fit_transform(docs)
    return X.toarray(), vectorizer.get_feature_names_out().tolist()


def assign_clusters(students: List[Student]) -> None:
    X, _ = compute_student_vectors(students)
    if X.shape[0] < 3:
        for idx, s in enumerate(students):
            s.cluster_label = idx % 3
        db.session.commit()
        return
    kmeans = KMeans(n_clusters=3, n_init=10, random_state=42)
    labels = kmeans.fit_predict(X)
    for s, lbl in zip(students, labels):
        s.cluster_label = int(lbl)
    db.session.commit()


def form_balanced_teams(students: List[Student], team_size: int = 3, teacher_id: int | None = None) -> List[Team]:
    # Group by cluster
    buckets: Dict[int, List[Student]] = {0: [], 1: [], 2: []}
    for s in students:
        buckets.get(s.cluster_label or 0, buckets[0]).append(s)

    # Round-robin create teams with one from each bucket when possible
    teams: List[Team] = []
    i = 1
    while any(buckets.values()):
        members: List[Student] = []
        for k in [0, 1, 2]:
            if buckets[k]:
                members.append(buckets[k].pop(0))
        # Fill remaining spots from any bucket
        all_remaining = [s for b in buckets.values() for s in b]
        while len(members) < team_size and all_remaining:
            members.append(all_remaining.pop(0))
        if not members:
            break
        team = Team(name=f"Team-{i}", created_by_teacher_id=teacher_id)
        db.session.add(team)
        db.session.flush()
        for m in members:
            db.session.add(TeamMembership(team_id=team.id, student_id=m.id))
        teams.append(team)
        i += 1
        # Remove assigned from buckets
        ids_assigned = {m.id for m in members}
        for k in [0, 1, 2]:
            buckets[k] = [s for s in buckets[k] if s.id not in ids_assigned]
    db.session.commit()
    return teams


def recommend_courses_for_student(student: Student, top_n: int = 12) -> List[Course]:
    """
    Recommend courses by comparing Career Plan with course Category column.
    All comparisons are done in lowercase.
    """
    courses = Course.query.all()
    
    if not courses:
        return []
    
    # Convert career plan to lowercase
    career_plan_lower = (student.career_plan or '').lower().strip()
    
    if not career_plan_lower:
        # If no career plan, return first courses
        return courses[:top_n]
    
    # Extract keywords from career plan
    career_keywords = [word.strip() for word in career_plan_lower.split() if len(word.strip()) > 2]
    
    # Score each course based on category matching
    course_scores = []
    for course in courses:
        score = 0
        
        # Convert all course fields to lowercase
        course_title_lower = (course.title or '').lower()
        course_category_lower = (course.category or '').lower()
        course_sub_category_lower = (course.sub_category or '').lower()
        course_skills_lower = (course.skills or '').lower()
        course_intro_lower = (course.short_intro or '').lower()
        
        # Priority 1: Check if career plan matches category directly
        if career_plan_lower in course_category_lower or course_category_lower in career_plan_lower:
            score += 100  # Very high score for direct category match
        
        # Priority 2: Check if career plan matches sub-category
        if career_plan_lower in course_sub_category_lower or course_sub_category_lower in career_plan_lower:
            score += 80
        
        # Priority 3: Check individual keywords against category
        for keyword in career_keywords:
            # Match in category
            if keyword in course_category_lower:
                score += 30
            # Match in sub-category
            if keyword in course_sub_category_lower:
                score += 25
            # Match in title
            if keyword in course_title_lower:
                score += 20
            # Match in skills
            if keyword in course_skills_lower:
                score += 10
            # Match in intro
            if keyword in course_intro_lower:
                score += 5
        
        course_scores.append((course, score))
    
    # Sort by score (highest first)
    course_scores.sort(key=lambda x: x[1], reverse=True)
    
    # Return courses with score > 0, or top courses if none match
    matched_courses = [c for c, s in course_scores if s > 0]
    
    if matched_courses:
        return matched_courses[:top_n]
    else:
        # If no matches, return top courses anyway
        return [c for c, s in course_scores[:top_n]]


def csv_requirements_text() -> str:
    return (
        "CSV Requirements:\n"
        "- Columns required: Name, Year Of Study, Technical Skills, Communication, Team work, Leadership, Career Plan, Experiences, CGPA\n"
        "- Communication/Team work/Leadership: values in {beginner, intermediate, advanced} or 1/2/3\n"
        "- Technical Skills: comma-separated (use 'nil' if none)\n"
        "- Year Of Study: Roman numerals (I, II, III, IV) or Arabic numerals (1, 2, 3, 4)\n"
        "- CGPA: numeric value (empty/nil/no treated as 0)\n"
    )


def how_to_upload_excel_text() -> str:
    return (
        "How to upload your Excel online:\n"
        "1) Save your file as .xlsx.\n"
        "2) In Teacher Dashboard, use 'Upload Course Catalog (Excel)'.\n"
        "3) Required columns only: Title, URL, Short Intro, Category, Sub-Category, Course Type, Language, Subtitle Languages, Skills, Instructors, Rating, Number of viewers, Duration, Site. Extra columns are ignored.\n"
        "4) Large files are supported up to 32MB.\n"
    )

