from datetime import datetime
from typing import Optional
from flask_login import UserMixin
from sqlalchemy import String, Integer, Float, DateTime, ForeignKey, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship
from enum import Enum  # ✅ use Python's Enum explicitly
from . import db, login_manager


# --- Enum for Roles ---
class RoleEnum(str, Enum):  # ✅ inherits from str for compatibility
    student = "student"
    teacher = "teacher"


# --- User Table ---
class User(db.Model, UserMixin):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False)  # 'student' or 'teacher'
    name: Mapped[Optional[str]] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    student_profile: Mapped[Optional["Student"]] = relationship("Student", back_populates="user", uselist=False)
    teacher_profile: Mapped[Optional["Teacher"]] = relationship("Teacher", back_populates="user", uselist=False)


@login_manager.user_loader
def load_user(user_id: str):
    return User.query.get(int(user_id))


# --- Teacher Table ---
class Teacher(db.Model):
    __tablename__ = "teachers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), unique=True)
    department: Mapped[Optional[str]] = mapped_column(String(255))
    bio: Mapped[Optional[str]] = mapped_column(Text)

    user: Mapped["User"] = relationship("User", back_populates="teacher_profile")
    teams: Mapped[list["Team"]] = relationship("Team", back_populates="teacher", cascade="all, delete-orphan")


# --- Student Table ---
class Student(db.Model):
    __tablename__ = "students"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), unique=True)

    roll: Mapped[Optional[str]] = mapped_column(String(64))
    year_of_study: Mapped[Optional[int]] = mapped_column(Integer)
    cgpa: Mapped[float] = mapped_column(Float, default=0.0)

    technical_skills_raw: Mapped[Optional[str]] = mapped_column(Text)
    comm: Mapped[int] = mapped_column(Integer, default=0)
    teamwork: Mapped[int] = mapped_column(Integer, default=0)
    leadership: Mapped[int] = mapped_column(Integer, default=0)
    career_plan: Mapped[Optional[str]] = mapped_column(String(255))
    experiences: Mapped[Optional[str]] = mapped_column(Text)
    cluster_label: Mapped[Optional[int]] = mapped_column(Integer)
    
    # Additional fields for skill gap analysis
    skill_gaps: Mapped[Optional[str]] = mapped_column(Text)  # JSON string of skill gaps
    recommended_courses: Mapped[Optional[str]] = mapped_column(Text)  # JSON string of course IDs

    user: Mapped["User"] = relationship("User", back_populates="student_profile")
    memberships: Mapped[list["TeamMembership"]] = relationship("TeamMembership", back_populates="student")


# --- Team Table ---
class Team(db.Model):
    __tablename__ = "teams"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(128), unique=True)
    created_by_teacher_id: Mapped[Optional[int]] = mapped_column(ForeignKey("teachers.id"))

    memberships: Mapped[list["TeamMembership"]] = relationship("TeamMembership", back_populates="team", cascade="all, delete-orphan")
    teacher: Mapped["Teacher"] = relationship("Teacher", back_populates="teams")


# --- Team Membership Table ---
class TeamMembership(db.Model):
    __tablename__ = "team_memberships"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    team_id: Mapped[int] = mapped_column(ForeignKey("teams.id"))
    student_id: Mapped[int] = mapped_column(ForeignKey("students.id"))
    role_hint: Mapped[Optional[str]] = mapped_column(String(64))

    team: Mapped["Team"] = relationship("Team", back_populates="memberships")
    student: Mapped["Student"] = relationship("Student", back_populates="memberships")

    __table_args__ = (
        UniqueConstraint("team_id", "student_id", name="uq_team_student"),
    )


# --- Courses Table ---
class Course(db.Model):
    __tablename__ = "courses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(512), index=True)
    url: Mapped[Optional[str]] = mapped_column(String(1024))
    short_intro: Mapped[Optional[str]] = mapped_column(Text)
    category: Mapped[Optional[str]] = mapped_column(String(255))
    sub_category: Mapped[Optional[str]] = mapped_column(String(255))
    course_type: Mapped[Optional[str]] = mapped_column(String(64))
    language: Mapped[Optional[str]] = mapped_column(String(64))
    subtitle_languages: Mapped[Optional[str]] = mapped_column(String(255))
    skills: Mapped[Optional[str]] = mapped_column(Text)
    instructors: Mapped[Optional[str]] = mapped_column(String(255))
    rating: Mapped[Optional[float]] = mapped_column(Float)
    num_viewers: Mapped[Optional[int]] = mapped_column(Integer)
    duration: Mapped[Optional[str]] = mapped_column(String(64))
    site: Mapped[Optional[str]] = mapped_column(String(128))
