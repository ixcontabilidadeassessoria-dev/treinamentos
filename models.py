import re
from datetime import datetime
from urllib.parse import urlparse, parse_qs

from flask_login import UserMixin
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import check_password_hash, generate_password_hash

db = SQLAlchemy()

ROLES = {"admin": "Administrador", "colaborador": "Colaborador", "cliente": "Cliente"}
AUDIENCES = {"cliente": "Clientes", "colaborador": "Colaboradores", "todos": "Todos"}
COVERS = {
    "gestao": "Gestão empresarial",
    "financas": "Finanças",
    "documentos": "Documentos e rotinas",
    "sucesso": "Sucesso do cliente",
    "equipe": "Equipe e pessoas",
    "fiscal": "Impostos e fiscal",
}


def now():
    return datetime.now()


class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(180), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), nullable=False, default="cliente")
    company = db.Column(db.String(160), default="")
    active = db.Column(db.Boolean, default=True, nullable=False)
    created_at = db.Column(db.DateTime, default=now)
    last_login = db.Column(db.DateTime)
    last_heartbeat = db.Column(db.DateTime)

    def set_password(self, raw):
        self.password_hash = generate_password_hash(raw)

    def check_password(self, raw):
        return check_password_hash(self.password_hash, raw)

    @property
    def is_active(self):
        return self.active

    @property
    def is_admin(self):
        return self.role == "admin"

    @property
    def role_label(self):
        return ROLES.get(self.role, self.role)


class Course(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text, default="")
    audience = db.Column(db.String(20), nullable=False, default="cliente")
    published = db.Column(db.Boolean, default=False, nullable=False)
    # capa: "" = automática (tema), uma chave de COVERS, "video" = imagem do 1º vídeo, ou link https de uma imagem
    cover_image = db.Column(db.String(500), default="")
    created_at = db.Column(db.DateTime, default=now)
    modules = db.relationship(
        "Module", backref="course", order_by="Module.position",
        cascade="all, delete-orphan",
    )

    @property
    def lessons(self):
        return [lesson for m in self.modules for lesson in m.lessons]

    @property
    def cover(self):
        choice = (self.cover_image or "").strip()
        if choice.startswith("https://"):
            return choice
        if choice == "video":
            thumb = next((lesson.thumbnail for lesson in self.lessons if lesson.thumbnail), "")
            if thumb:
                return thumb
        key = choice if choice in COVERS else list(COVERS)[(self.id or 0) % len(COVERS)]
        return f"/static/capas/{key}.svg"

    @property
    def total_minutes(self):
        return sum(lesson.duration_min or 0 for lesson in self.lessons)

    @property
    def audience_label(self):
        return AUDIENCES.get(self.audience, self.audience)

    def visible_to(self, user):
        if user.is_admin:
            return True
        return self.published and self.audience in ("todos", user.role)


class Module(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    course_id = db.Column(db.Integer, db.ForeignKey("course.id"), nullable=False)
    title = db.Column(db.String(200), nullable=False)
    position = db.Column(db.Integer, default=0)
    lessons = db.relationship(
        "Lesson", backref="module", order_by="Lesson.position",
        cascade="all, delete-orphan",
    )


class Lesson(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    module_id = db.Column(db.Integer, db.ForeignKey("module.id"), nullable=False)
    title = db.Column(db.String(200), nullable=False)
    video_url = db.Column(db.String(500), default="")
    content = db.Column(db.Text, default="")
    attachment_url = db.Column(db.String(500), default="")
    attachment_name = db.Column(db.String(200), default="")
    duration_min = db.Column(db.Integer, default=0)
    position = db.Column(db.Integer, default=0)
    progress = db.relationship("LessonProgress", backref="lesson", cascade="all, delete-orphan")
    study_times = db.relationship("StudyTime", backref="lesson", cascade="all, delete-orphan")

    @property
    def course(self):
        return self.module.course

    @property
    def embed_url(self):
        return to_embed_url(self.video_url)

    @property
    def thumbnail(self):
        vid = youtube_id(self.video_url)
        return f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg" if vid else ""


class LessonProgress(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    lesson_id = db.Column(db.Integer, db.ForeignKey("lesson.id"), nullable=False, index=True)
    seconds = db.Column(db.Integer, default=0, nullable=False)
    completed = db.Column(db.Boolean, default=False, nullable=False)
    completed_at = db.Column(db.DateTime)
    first_seen = db.Column(db.DateTime, default=now)
    last_seen = db.Column(db.DateTime, default=now)
    user = db.relationship("User", backref=db.backref("progress", cascade="all, delete-orphan"))
    __table_args__ = (db.UniqueConstraint("user_id", "lesson_id"),)


class StudyTime(db.Model):
    """Tempo de estudo por dia, para relatórios por período."""
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    lesson_id = db.Column(db.Integer, db.ForeignKey("lesson.id"), nullable=False)
    day = db.Column(db.Date, nullable=False, index=True)
    seconds = db.Column(db.Integer, default=0, nullable=False)
    user = db.relationship("User", backref=db.backref("study_times", cascade="all, delete-orphan"))
    __table_args__ = (db.UniqueConstraint("user_id", "lesson_id", "day"),)


def youtube_id(url):
    url = (url or "").strip()
    if not url:
        return None
    p = urlparse(url)
    host = re.sub(r"^(www\.|m\.)", "", p.netloc.lower())
    if host == "youtu.be":
        return p.path.strip("/").split("/")[0] or None
    if host.endswith("youtube.com") or host.endswith("youtube-nocookie.com"):
        if p.path == "/watch":
            return parse_qs(p.query).get("v", [None])[0]
        m = re.match(r"^/(embed|shorts|live)/([\w-]+)", p.path)
        if m:
            return m.group(2)
    return None


def to_embed_url(url):
    """Converte links do YouTube/Vimeo em links de incorporação. Outros (ex.: Panda Video) passam direto."""
    url = (url or "").strip()
    if not url:
        return ""
    p = urlparse(url)
    host = re.sub(r"^(www\.|m\.)", "", p.netloc.lower())
    vid = youtube_id(url)
    if vid:
        return f"https://www.youtube-nocookie.com/embed/{vid}?rel=0&modestbranding=1"
    if host == "vimeo.com":
        m = re.match(r"^/(\d+)", p.path)
        if m:
            return f"https://player.vimeo.com/video/{m.group(1)}"
    return url
