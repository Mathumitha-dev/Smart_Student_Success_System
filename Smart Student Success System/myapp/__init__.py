from flask import Flask
from flask_sqlalchemy import SQLAlchemy
from flask_login import LoginManager
import os

# Initialize extensions
db = SQLAlchemy()
login_manager = LoginManager()

def create_app():
    app = Flask(__name__, template_folder='../templates')
    app.config['SECRET_KEY'] = 'your_secret_key_change_this_in_production'
    app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///database.db'
    app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
    app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {
        'connect_args': {
            'timeout': 30,  # Increase timeout to 30 seconds
            'check_same_thread': False
        },
        'pool_pre_ping': True,
        'pool_recycle': 3600
    }
    app.config['UPLOAD_FOLDER'] = os.path.join(os.getcwd(), 'uploads')
    
    # Create uploads directory if it doesn't exist
    os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)

    db.init_app(app)
    login_manager.init_app(app)
    login_manager.login_view = 'main.login'
    login_manager.login_message = 'Please log in to access this page.'

    from .routes import main
    app.register_blueprint(main)

    from . import models
    with app.app_context():
        db.create_all()
        # Lightweight auto-migration for newly added columns in existing SQLite DB
        from sqlalchemy import text
        conn = db.engine.connect()
        try:
            # Enable WAL mode for better concurrency
            conn.execute(text("PRAGMA journal_mode=WAL"))
            conn.execute(text("PRAGMA busy_timeout=30000"))  # 30 seconds
            conn.commit()
            
            cols = conn.execute(text("PRAGMA table_info(students)")).fetchall()
            existing = {row[1] for row in cols}
            if 'skill_gaps' not in existing:
                conn.execute(text("ALTER TABLE students ADD COLUMN skill_gaps TEXT"))
                conn.commit()
            if 'recommended_courses' not in existing:
                conn.execute(text("ALTER TABLE students ADD COLUMN recommended_courses TEXT"))
                conn.commit()
        finally:
            conn.close()

    return app
