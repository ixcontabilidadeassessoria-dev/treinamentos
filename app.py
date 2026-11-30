import csv
import io
import os
import secrets
from datetime import date, datetime, timedelta
from functools import wraps

from dotenv import load_dotenv
from flask import (Flask, Response, abort, flash, get_flashed_messages,
                   jsonify, redirect, render_template, request, url_for)
from flask_login import (LoginManager, current_user, login_required,
                         login_user, logout_user)
from flask_wtf.csrf import CSRFProtect
from sqlalchemy import func

from models import (AUDIENCES, COVERS, ROLES, Course, Lesson, LessonProgress, Module,
                    StudyTime, User, db, now)

load_dotenv()

HEARTBEAT_SECONDS = 15  # intervalo do "pulso" enviado pela página da aula

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
app = Flask(__name__, instance_path=os.path.join(BASE_DIR, "instance"))
os.makedirs(app.instance_path, exist_ok=True)


def _secret_key():
    if os.environ.get("SECRET_KEY"):
        return os.environ["SECRET_KEY"]
    path = os.path.join(app.instance_path, "secret_key")
    if not os.path.exists(path):
        with open(path, "w") as f:
            f.write(secrets.token_hex(32))
    with open(path) as f:
        return f.read().strip()


_db_url = os.environ.get("DATABASE_URL") or "sqlite:///" + os.path.join(app.instance_path, "plataforma.db")
if _db_url.startswith("postgres://"):
    _db_url = "postgresql://" + _db_url[len("postgres://"):]

app.config.update(
    SECRET_KEY=_secret_key(),
    SQLALCHEMY_DATABASE_URI=_db_url,
    SQLALCHEMY_ENGINE_OPTIONS={"pool_pre_ping": True},
    APP_NAME=os.environ.get("APP_NAME", "IX Treinamentos"),
    BRAND_COLOR=os.environ.get("BRAND_COLOR", "#0b3a66"),    # azul-marinho do logo
    BRAND_COLOR_2=os.environ.get("BRAND_COLOR_2", "#1861a1"),  # azul claro do logo
    ACCENT_COLOR=os.environ.get("ACCENT_COLOR", "#b80d0f"),  # vermelho do logo
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("HTTPS", "") == "1",
    REMEMBER_COOKIE_DURATION=timedelta(days=14),
)

db.init_app(app)
csrf = CSRFProtect(app)
login_manager = LoginManager(app)
login_manager.login_view = "login"
login_manager.login_message = "Entre para acessar os treinamentos."

if os.environ.get("HTTPS") == "1":
    # atrás do proxy do Render: respeita https e o domínio original
    from werkzeug.middleware.proxy_fix import ProxyFix
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

def upgrade_schema():
    """Acrescenta colunas novas em bancos já existentes (sem apagar dados)."""
    from sqlalchemy import inspect, text
    added = {"course": {"cover_image": "VARCHAR(500) DEFAULT ''"}}
    insp = inspect(db.engine)
    for table, cols in added.items():
        existing = {c["name"] for c in insp.get_columns(table)}
        for col, ddl in cols.items():
            if col not in existing:
                db.session.execute(text(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}"))
    db.session.commit()


with app.app_context():
    db.create_all()
    upgrade_schema()
    db.engine.dispose()  # não compartilhar conexões entre processos do gunicorn


@login_manager.user_loader
def load_user(user_id):
    return db.session.get(User, int(user_id))


# ---------------------------------------------------------------- utilidades

def admin_required(view):
    @wraps(view)
    @login_required
    def wrapper(*args, **kwargs):
        if not current_user.is_admin:
            abort(403)
        return view(*args, **kwargs)
    return wrapper


def gen_password(n=8):
    alphabet = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "".join(secrets.choice(alphabet) for _ in range(n))


@app.template_filter("tempo")
def fmt_time(seconds):
    seconds = int(seconds or 0)
    if seconds < 60:
        return "0min" if seconds == 0 else "<1min"
    h, m = divmod(seconds // 60, 60)
    return f"{h}h {m:02d}min" if h else f"{m}min"


@app.template_filter("datahora")
def fmt_dt(value):
    return value.strftime("%d/%m/%Y %H:%M") if value else "—"


@app.context_processor
def inject_globals():
    return {"APP_NAME": app.config["APP_NAME"], "BRAND_COLOR": app.config["BRAND_COLOR"],
            "BRAND_COLOR_2": app.config["BRAND_COLOR_2"], "ACCENT_COLOR": app.config["ACCENT_COLOR"],
            "ROLES": ROLES, "AUDIENCES": AUDIENCES, "COVERS": COVERS}


def progress_map(user_id, lesson_ids):
    if not lesson_ids:
        return {}
    rows = LessonProgress.query.filter(
        LessonProgress.user_id == user_id, LessonProgress.lesson_id.in_(lesson_ids)).all()
    return {p.lesson_id: p for p in rows}


def course_stats(user_id, course):
    lessons = course.lessons
    pm = progress_map(user_id, [lesson.id for lesson in lessons])
    done = sum(1 for p in pm.values() if p.completed)
    total = len(lessons)
    seconds = sum(p.seconds for p in pm.values())
    last = max((p.last_seen for p in pm.values()), default=None)
    nxt = next((lesson for lesson in lessons
                if not (pm.get(lesson.id) and pm[lesson.id].completed)), None)
    return {"done": done, "total": total, "pct": round(100 * done / total) if total else 0,
            "seconds": seconds, "last": last, "started": bool(pm), "map": pm, "next": nxt}


def get_progress(user_id, lesson_id):
    p = LessonProgress.query.filter_by(user_id=user_id, lesson_id=lesson_id).first()
    if not p:
        p = LessonProgress(user_id=user_id, lesson_id=lesson_id, seconds=0)
        db.session.add(p)
    return p


def safe_next(target):
    if target and target.startswith("/") and not target.startswith("//"):
        return target
    return None


def move_item(items, item, direction):
    items = list(items)
    for i, it in enumerate(items):
        it.position = i
    i = items.index(item)
    j = i - 1 if direction == "up" else i + 1
    if 0 <= j < len(items):
        items[i].position, items[j].position = items[j].position, items[i].position


def parse_period():
    today = date.today()
    try:
        start = date.fromisoformat(request.args.get("inicio", ""))
    except ValueError:
        start = today - timedelta(days=29)
    try:
        end = date.fromisoformat(request.args.get("fim", ""))
    except ValueError:
        end = today
    return start, end


def csv_response(filename, header, rows):
    buf = io.StringIO()
    buf.write("﻿")  # BOM para o Excel abrir acentos corretamente
    w = csv.writer(buf, delimiter=";")
    w.writerow(header)
    w.writerows(rows)
    return Response(buf.getvalue(), mimetype="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename={filename}"})


# ---------------------------------------------------------------- acesso

@app.route("/configurar", methods=["GET", "POST"])
def setup():
    if User.query.filter_by(role="admin").first():
        return redirect(url_for("login"))
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        pw = request.form.get("password", "")
        if not name or not email or len(pw) < 8:
            flash("Preencha nome, e-mail e uma senha de pelo menos 8 caracteres.", "error")
        else:
            u = User(name=name, email=email, role="admin")
            u.set_password(pw)
            db.session.add(u)
            db.session.commit()
            login_user(u)
            flash("Administrador criado. Bem-vindo!", "ok")
            return redirect(url_for("admin_dashboard"))
    return render_template("setup.html")


@app.route("/entrar", methods=["GET", "POST"])
def login():
    if not User.query.filter_by(role="admin").first():
        get_flashed_messages()  # descarta o aviso de "entre para acessar"
        return redirect(url_for("setup"))
    if current_user.is_authenticated:
        return redirect(url_for("index"))
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        u = User.query.filter_by(email=email).first()
        if u and u.check_password(request.form.get("password", "")):
            if not u.active:
                flash("Seu acesso está desativado. Fale com o escritório.", "error")
            else:
                login_user(u, remember=bool(request.form.get("remember")))
                u.last_login = now()
                db.session.commit()
                return redirect(safe_next(request.args.get("next")) or url_for("index"))
        else:
            flash("E-mail ou senha incorretos.", "error")
    return render_template("login.html")


@app.route("/sair", methods=["POST"])
@login_required
def logout():
    logout_user()
    return redirect(url_for("login"))


@app.route("/conta/senha", methods=["GET", "POST"])
@login_required
def change_password():
    if request.method == "POST":
        cur = request.form.get("current", "")
        new = request.form.get("new", "")
        if not current_user.check_password(cur):
            flash("Senha atual incorreta.", "error")
        elif len(new) < 8:
            flash("A nova senha precisa ter pelo menos 8 caracteres.", "error")
        elif new != request.form.get("confirm", ""):
            flash("As senhas não conferem.", "error")
        else:
            current_user.set_password(new)
            db.session.commit()
            flash("Senha alterada.", "ok")
            return redirect(url_for("index"))
    return render_template("change_password.html")


# ---------------------------------------------------------------- área do aluno

@app.route("/")
@login_required
def index():
    if current_user.is_admin and not request.args.get("ver"):
        return redirect(url_for("admin_dashboard"))
    courses = [c for c in Course.query.order_by(Course.created_at.desc()).all()
               if c.visible_to(current_user)]
    cards = [(c, course_stats(current_user.id, c)) for c in courses if c.lessons]
    in_progress = sorted([x for x in cards if x[1]["started"] and x[1]["pct"] < 100],
                         key=lambda x: x[1]["last"] or datetime.min, reverse=True)
    totals = {
        "lessons_done": sum(s["done"] for _, s in cards),
        "lessons_total": sum(s["total"] for _, s in cards),
        "seconds": sum(s["seconds"] for _, s in cards),
        "courses_done": sum(1 for _, s in cards if s["pct"] == 100),
    }
    totals["pct"] = round(100 * totals["lessons_done"] / totals["lessons_total"]) if totals["lessons_total"] else 0
    hero = in_progress[0] if in_progress else next(((c, s) for c, s in cards if s["pct"] < 100), None)
    return render_template("aluno/index.html", cards=cards, in_progress=in_progress,
                           totals=totals, hero=hero)


@app.route("/curso/<int:course_id>")
@login_required
def course_view(course_id):
    course = db.get_or_404(Course, course_id)
    if not course.visible_to(current_user):
        abort(404)
    stats = course_stats(current_user.id, course)
    return render_template("aluno/course.html", course=course, stats=stats, next_lesson=stats["next"],
                           celebrate=request.args.get("concluido") == "1" and stats["pct"] == 100)


@app.route("/aula/<int:lesson_id>")
@login_required
def lesson_view(lesson_id):
    lesson = db.get_or_404(Lesson, lesson_id)
    course = lesson.course
    if not course.visible_to(current_user):
        abort(404)
    lessons = course.lessons
    idx = lessons.index(lesson)
    prev_l = lessons[idx - 1] if idx > 0 else None
    next_l = lessons[idx + 1] if idx + 1 < len(lessons) else None
    prog = get_progress(current_user.id, lesson.id)
    prog.last_seen = now()
    db.session.commit()
    stats = course_stats(current_user.id, course)
    return render_template("aluno/lesson.html", lesson=lesson, course=course, prog=prog,
                           prev_l=prev_l, next_l=next_l, stats=stats, idx=idx + 1,
                           just_done=request.args.get("feito") == "1",
                           heartbeat=HEARTBEAT_SECONDS)


@app.route("/aula/<int:lesson_id>/concluir", methods=["POST"])
@login_required
def lesson_complete(lesson_id):
    lesson = db.get_or_404(Lesson, lesson_id)
    if not lesson.course.visible_to(current_user):
        abort(404)
    prog = get_progress(current_user.id, lesson.id)
    prog.completed = not prog.completed
    prog.completed_at = now() if prog.completed else None
    db.session.commit()
    if prog.completed:
        lessons = lesson.course.lessons
        idx = lessons.index(lesson)
        stats = course_stats(current_user.id, lesson.course)
        if stats["pct"] == 100:
            return redirect(url_for("course_view", course_id=lesson.course.id, concluido=1))
        target = lessons[idx + 1] if idx + 1 < len(lessons) else stats["next"]
        return redirect(url_for("lesson_view", lesson_id=target.id, feito=1))
    return redirect(url_for("lesson_view", lesson_id=lesson.id))


@app.route("/api/pulso", methods=["POST"])
@login_required
def heartbeat():
    """Soma tempo de estudo. O crédito é limitado pelo tempo real desde o último
    pulso do usuário, então várias abas abertas não multiplicam o tempo."""
    data = request.get_json(silent=True) or {}
    lesson = db.session.get(Lesson, int(data.get("lesson_id") or 0))
    if not lesson or not lesson.course.visible_to(current_user):
        abort(404)
    t = now()
    last = current_user.last_heartbeat
    if last is None:
        credit = HEARTBEAT_SECONDS
    else:
        credit = int(min(HEARTBEAT_SECONDS, max(0, (t - last).total_seconds())))
    current_user.last_heartbeat = t
    prog = get_progress(current_user.id, lesson.id)
    prog.seconds = (prog.seconds or 0) + credit
    prog.last_seen = t
    st = StudyTime.query.filter_by(user_id=current_user.id, lesson_id=lesson.id, day=t.date()).first()
    if not st:
        st = StudyTime(user_id=current_user.id, lesson_id=lesson.id, day=t.date(), seconds=0)
        db.session.add(st)
    st.seconds = (st.seconds or 0) + credit
    db.session.commit()
    return jsonify(ok=True, credited=credit, total=prog.seconds)


# ---------------------------------------------------------------- admin: painel

@app.route("/admin")
@admin_required
def admin_dashboard():
    since = date.today() - timedelta(days=29)
    seconds_30 = db.session.query(func.coalesce(func.sum(StudyTime.seconds), 0)) \
        .filter(StudyTime.day >= since).scalar()
    active_30 = db.session.query(func.count(func.distinct(StudyTime.user_id))) \
        .filter(StudyTime.day >= since).scalar()
    counts = {r: User.query.filter_by(role=r, active=True).count() for r in ROLES}
    recent = LessonProgress.query.order_by(LessonProgress.last_seen.desc()).limit(12).all()
    return render_template("admin/dashboard.html", seconds_30=seconds_30, active_30=active_30,
                           counts=counts, courses=Course.query.count(), recent=recent)


# ---------------------------------------------------------------- admin: cursos

@app.route("/admin/cursos")
@admin_required
def admin_courses():
    return render_template("admin/courses.html",
                           courses=Course.query.order_by(Course.created_at.desc()).all())


def _course_from_form(course):
    course.title = request.form.get("title", "").strip()
    course.description = request.form.get("description", "").strip()
    course.audience = request.form.get("audience") if request.form.get("audience") in AUDIENCES else "cliente"
    course.published = bool(request.form.get("published"))
    cover = request.form.get("cover_image", "").strip()
    custom = request.form.get("cover_url", "").strip()
    if cover == "url" and custom.startswith("https://"):
        course.cover_image = custom[:500]
    elif cover in COVERS or cover in ("video", ""):
        course.cover_image = cover
    return bool(course.title)


@app.route("/admin/cursos/novo", methods=["GET", "POST"])
@admin_required
def admin_course_new():
    course = Course(audience="cliente")
    if request.method == "POST":
        if _course_from_form(course):
            db.session.add(course)
            db.session.flush()
            db.session.add(Module(course_id=course.id, title="Módulo 1", position=0))
            db.session.commit()
            flash("Curso criado. Agora adicione as aulas.", "ok")
            return redirect(url_for("admin_course_edit", course_id=course.id))
        flash("Informe o título do curso.", "error")
    return render_template("admin/course_form.html", course=course, new=True)


@app.route("/admin/cursos/<int:course_id>", methods=["GET", "POST"])
@admin_required
def admin_course_edit(course_id):
    course = db.get_or_404(Course, course_id)
    if request.method == "POST":
        if _course_from_form(course):
            db.session.commit()
            flash("Curso salvo.", "ok")
        else:
            flash("Informe o título do curso.", "error")
        return redirect(url_for("admin_course_edit", course_id=course.id))
    return render_template("admin/course_form.html", course=course, new=False)


@app.route("/admin/cursos/<int:course_id>/excluir", methods=["POST"])
@admin_required
def admin_course_delete(course_id):
    course = db.get_or_404(Course, course_id)
    db.session.delete(course)
    db.session.commit()
    flash("Curso excluído.", "ok")
    return redirect(url_for("admin_courses"))


@app.route("/admin/cursos/<int:course_id>/modulos", methods=["POST"])
@admin_required
def admin_module_add(course_id):
    course = db.get_or_404(Course, course_id)
    title = request.form.get("title", "").strip() or f"Módulo {len(course.modules) + 1}"
    db.session.add(Module(course_id=course.id, title=title, position=len(course.modules)))
    db.session.commit()
    return redirect(url_for("admin_course_edit", course_id=course.id) + "#estrutura")


@app.route("/admin/modulos/<int:module_id>", methods=["POST"])
@admin_required
def admin_module_rename(module_id):
    m = db.get_or_404(Module, module_id)
    m.title = request.form.get("title", "").strip() or m.title
    db.session.commit()
    return redirect(url_for("admin_course_edit", course_id=m.course_id) + "#estrutura")


@app.route("/admin/modulos/<int:module_id>/excluir", methods=["POST"])
@admin_required
def admin_module_delete(module_id):
    m = db.get_or_404(Module, module_id)
    cid = m.course_id
    db.session.delete(m)
    db.session.commit()
    flash("Módulo excluído.", "ok")
    return redirect(url_for("admin_course_edit", course_id=cid) + "#estrutura")


@app.route("/admin/modulos/<int:module_id>/mover/<direction>", methods=["POST"])
@admin_required
def admin_module_move(module_id, direction):
    m = db.get_or_404(Module, module_id)
    move_item(m.course.modules, m, direction)
    db.session.commit()
    return redirect(url_for("admin_course_edit", course_id=m.course_id) + "#estrutura")


def _lesson_from_form(lesson):
    lesson.title = request.form.get("title", "").strip()
    lesson.video_url = request.form.get("video_url", "").strip()
    lesson.content = request.form.get("content", "").strip()
    lesson.attachment_url = request.form.get("attachment_url", "").strip()
    lesson.attachment_name = request.form.get("attachment_name", "").strip()
    try:
        lesson.duration_min = max(0, int(request.form.get("duration_min") or 0))
    except ValueError:
        lesson.duration_min = 0
    new_module = request.form.get("module_id", type=int)
    if new_module:
        lesson.module_id = new_module
    return bool(lesson.title)


@app.route("/admin/modulos/<int:module_id>/aulas/nova", methods=["GET", "POST"])
@admin_required
def admin_lesson_new(module_id):
    m = db.get_or_404(Module, module_id)
    lesson = Lesson(module_id=m.id)
    if request.method == "POST":
        if _lesson_from_form(lesson):
            target = db.session.get(Module, lesson.module_id)
            if not target or target.course_id != m.course_id:
                abort(400)
            lesson.position = len(target.lessons)
            db.session.add(lesson)
            db.session.commit()
            flash("Aula criada.", "ok")
            if request.form.get("another"):
                return redirect(url_for("admin_lesson_new", module_id=lesson.module_id))
            return redirect(url_for("admin_course_edit", course_id=m.course_id) + "#estrutura")
        flash("Informe o título da aula.", "error")
    return render_template("admin/lesson_form.html", lesson=lesson, course=m.course, module=m, new=True)


@app.route("/admin/aulas/<int:lesson_id>", methods=["GET", "POST"])
@admin_required
def admin_lesson_edit(lesson_id):
    lesson = db.get_or_404(Lesson, lesson_id)
    course = lesson.course
    if request.method == "POST":
        old_module = lesson.module_id
        if _lesson_from_form(lesson):
            target = db.session.get(Module, lesson.module_id)
            if not target or target.course_id != course.id:
                abort(400)
            if lesson.module_id != old_module:
                lesson.position = len(target.lessons)
            db.session.commit()
            flash("Aula salva.", "ok")
            return redirect(url_for("admin_course_edit", course_id=course.id) + "#estrutura")
        flash("Informe o título da aula.", "error")
    return render_template("admin/lesson_form.html", lesson=lesson, course=course,
                           module=lesson.module, new=False)


@app.route("/admin/aulas/<int:lesson_id>/excluir", methods=["POST"])
@admin_required
def admin_lesson_delete(lesson_id):
    lesson = db.get_or_404(Lesson, lesson_id)
    cid = lesson.course.id
    db.session.delete(lesson)
    db.session.commit()
    flash("Aula excluída.", "ok")
    return redirect(url_for("admin_course_edit", course_id=cid) + "#estrutura")


@app.route("/admin/aulas/<int:lesson_id>/mover/<direction>", methods=["POST"])
@admin_required
def admin_lesson_move(lesson_id, direction):
    lesson = db.get_or_404(Lesson, lesson_id)
    move_item(lesson.module.lessons, lesson, direction)
    db.session.commit()
    return redirect(url_for("admin_course_edit", course_id=lesson.course.id) + "#estrutura")


# ---------------------------------------------------------------- admin: usuários

@app.route("/admin/usuarios")
@admin_required
def admin_users():
    q = User.query
    role = request.args.get("perfil", "")
    if role in ROLES:
        q = q.filter_by(role=role)
    term = request.args.get("q", "").strip()
    if term:
        like = f"%{term}%"
        q = q.filter(db.or_(User.name.ilike(like), User.email.ilike(like), User.company.ilike(like)))
    return render_template("admin/users.html", users=q.order_by(User.name).all(), role=role, term=term)


@app.route("/admin/usuarios/novo", methods=["GET", "POST"])
@admin_required
def admin_user_new():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        role = request.form.get("role") if request.form.get("role") in ROLES else "cliente"
        if not name or "@" not in email:
            flash("Informe nome e um e-mail válido.", "error")
        elif User.query.filter_by(email=email).first():
            flash("Já existe um usuário com esse e-mail.", "error")
        else:
            pw = request.form.get("password", "").strip() or gen_password()
            u = User(name=name, email=email, role=role, company=request.form.get("company", "").strip())
            u.set_password(pw)
            db.session.add(u)
            db.session.commit()
            return render_template("admin/credentials.html", created=[(u, pw)], skipped=[])
    return render_template("admin/user_form.html", user=None)


@app.route("/admin/usuarios/importar", methods=["GET", "POST"])
@admin_required
def admin_users_import():
    if request.method == "POST":
        role = request.form.get("role") if request.form.get("role") in ROLES else "cliente"
        created, skipped = [], []
        for raw in request.form.get("lines", "").splitlines():
            if not raw.strip():
                continue
            parts = [p.strip() for p in raw.replace("\t", ";").replace(",", ";").split(";")]
            name = parts[0] if parts else ""
            email = (parts[1] if len(parts) > 1 else "").lower()
            company = parts[2] if len(parts) > 2 else ""
            if not name or "@" not in email:
                skipped.append((raw, "linha incompleta"))
                continue
            if User.query.filter_by(email=email).first():
                skipped.append((raw, "e-mail já cadastrado"))
                continue
            pw = gen_password()
            u = User(name=name, email=email, role=role, company=company)
            u.set_password(pw)
            db.session.add(u)
            db.session.flush()
            created.append((u, pw))
        db.session.commit()
        return render_template("admin/credentials.html", created=created, skipped=skipped)
    return render_template("admin/users_import.html")


@app.route("/admin/usuarios/<int:user_id>", methods=["GET", "POST"])
@admin_required
def admin_user_edit(user_id):
    u = db.get_or_404(User, user_id)
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        other = User.query.filter(User.email == email, User.id != u.id).first()
        if not request.form.get("name", "").strip() or "@" not in email:
            flash("Informe nome e um e-mail válido.", "error")
        elif other:
            flash("Outro usuário já usa esse e-mail.", "error")
        else:
            u.name = request.form["name"].strip()
            u.email = email
            u.company = request.form.get("company", "").strip()
            if u.id != current_user.id:
                u.role = request.form.get("role") if request.form.get("role") in ROLES else u.role
                u.active = bool(request.form.get("active"))
            reset = bool(request.form.get("reset_password"))
            pw = gen_password() if reset else None
            if pw:
                u.set_password(pw)
            db.session.commit()
            if pw:
                return render_template("admin/credentials.html", created=[(u, pw)], skipped=[], reset=True)
            flash("Usuário salvo.", "ok")
            return redirect(url_for("admin_users"))
    return render_template("admin/user_form.html", user=u)


# ---------------------------------------------------------------- admin: relatórios

@app.route("/admin/relatorios")
@admin_required
def admin_reports():
    start, end = parse_period()
    role = request.args.get("perfil", "")
    company = request.args.get("empresa", "").strip()
    q = User.query.filter(User.role != "admin")
    if role in ROLES:
        q = q.filter_by(role=role)
    if company:
        q = q.filter(User.company.ilike(f"%{company}%"))
    users = q.order_by(User.name).all()
    ids = [u.id for u in users]

    time_by_user = dict(db.session.query(StudyTime.user_id, func.sum(StudyTime.seconds))
                        .filter(StudyTime.user_id.in_(ids), StudyTime.day >= start, StudyTime.day <= end)
                        .group_by(StudyTime.user_id).all()) if ids else {}
    end_dt = datetime.combine(end, datetime.max.time())
    start_dt = datetime.combine(start, datetime.min.time())
    done_by_user = dict(db.session.query(LessonProgress.user_id, func.count(LessonProgress.id))
                        .filter(LessonProgress.user_id.in_(ids), LessonProgress.completed.is_(True),
                                LessonProgress.completed_at >= start_dt, LessonProgress.completed_at <= end_dt)
                        .group_by(LessonProgress.user_id).all()) if ids else {}
    last_by_user = dict(db.session.query(LessonProgress.user_id, func.max(LessonProgress.last_seen))
                        .filter(LessonProgress.user_id.in_(ids))
                        .group_by(LessonProgress.user_id).all()) if ids else {}

    rows = [{"user": u, "seconds": time_by_user.get(u.id, 0) or 0,
             "done": done_by_user.get(u.id, 0), "last": last_by_user.get(u.id)} for u in users]
    rows.sort(key=lambda r: r["seconds"], reverse=True)

    if request.args.get("formato") == "csv":
        return csv_response(
            f"relatorio_treinamentos_{start}_{end}.csv",
            ["Nome", "E-mail", "Perfil", "Empresa", "Tempo (min)", "Aulas concluídas no período", "Último acesso"],
            [[r["user"].name, r["user"].email, r["user"].role_label, r["user"].company,
              round(r["seconds"] / 60), r["done"], fmt_dt(r["last"])] for r in rows])
    return render_template("admin/reports.html", rows=rows, start=start, end=end, role=role,
                           company=company, total=sum(r["seconds"] for r in rows),
                           courses=Course.query.order_by(Course.title).all())


@app.route("/admin/relatorios/usuario/<int:user_id>")
@admin_required
def admin_report_user(user_id):
    u = db.get_or_404(User, user_id)
    courses = [c for c in Course.query.order_by(Course.title).all() if c.published and c.visible_to(u)]
    data = [(c, course_stats(u.id, c)) for c in courses]
    return render_template("admin/report_user.html", u=u, data=data)


@app.route("/admin/relatorios/curso/<int:course_id>")
@admin_required
def admin_report_course(course_id):
    course = db.get_or_404(Course, course_id)
    roles = ["cliente", "colaborador"] if course.audience == "todos" else [course.audience]
    users = User.query.filter(User.role.in_(roles), User.active.is_(True)).order_by(User.name).all()
    rows = [(u, course_stats(u.id, course)) for u in users]
    rows.sort(key=lambda r: (-r[1]["pct"], -r[1]["seconds"]))
    if request.args.get("formato") == "csv":
        return csv_response(
            f"curso_{course.id}.csv",
            ["Nome", "E-mail", "Perfil", "Empresa", "Progresso (%)", "Aulas concluídas", "Total de aulas",
             "Tempo (min)", "Último acesso"],
            [[u.name, u.email, u.role_label, u.company, s["pct"], s["done"], s["total"],
              round(s["seconds"] / 60), fmt_dt(s["last"])] for u, s in rows])
    return render_template("admin/report_course.html", course=course, rows=rows)


@app.route("/saude")
def health():
    return "ok"


@app.errorhandler(403)
def forbidden(e):
    return render_template("error.html", code=403, msg="Você não tem acesso a esta página."), 403


@app.errorhandler(404)
def not_found(e):
    return render_template("error.html", code=404, msg="Página não encontrada."), 404


if __name__ == "__main__":
    app.run(debug=True, port=5000)
