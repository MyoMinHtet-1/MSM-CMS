import csv
import io
import os
import re
import zipfile
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from functools import wraps
from typing import Optional, List, Dict, Any, Tuple

from flask import (
    Flask,
    request,
    jsonify,
    session,
    send_from_directory,
    Response,
    g,
)
from sqlalchemy import select, func, delete
from werkzeug.security import check_password_hash, generate_password_hash

from db import (
    DatabaseManager,
    AppUser,
    ContestYear,
    Category,
    Center,
    Student,
    Exam,
    ExamCategory,
    ExamQualifier,
    ExamRegistration,
    ExamResult,
    AuditLog,
    record_audit,
    sanitize_year_to_dbname,
    utcnow,
)


def parse_date(val: Any) -> Optional[date]:
    if not val:
        return None
    if isinstance(val, date):
        return val
    s = str(val).strip()
    if not s:
        return None
    return date.fromisoformat(s)


def parse_decimal(val: Any, field_name: str = "value", allow_none: bool = True) -> Optional[Decimal]:
    if val is None or str(val).strip() == "":
        if allow_none:
            return None
        raise ValueError(f"{field_name} is required.")
    try:
        return Decimal(str(val).strip())
    except (InvalidOperation, ValueError):
        raise ValueError(f"{field_name} must be a valid number.")


def create_app(test_config: Optional[Dict[str, Any]] = None) -> Flask:
    static_folder = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
    app = Flask(__name__, static_folder=static_folder, static_url_path="/static")

    app.config["SECRET_KEY"] = os.environ.get(
        "MOMC_SECRET_KEY", "momc-admin-secret-key-change-in-production"
    )
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

    if test_config:
        app.config.update(test_config)

    db_manager = DatabaseManager(
        mode=app.config.get("MOMC_DB_MODE"),
        pg_host=app.config.get("PGHOST"),
        pg_port=app.config.get("PGPORT"),
        pg_user=app.config.get("PGUSER"),
        pg_password=app.config.get("PGPASSWORD"),
        master_db_name=app.config.get("MOMC_MASTER_DB"),
        sqlite_dir=app.config.get("MOMC_SQLITE_DIR"),
    )
    db_manager.init_master_db(
        default_admin_user=os.environ.get("MOMC_ADMIN_USER", "admin"),
        default_admin_password=os.environ.get("MOMC_ADMIN_PASSWORD", "momc2026"),
        default_year_label=os.environ.get("MOMC_DEFAULT_YEAR", "2026-2027"),
    )
    app.extensions["db_manager"] = db_manager

    # -----------------------------------------------------------------
    # Helpers & Decorators
    # -----------------------------------------------------------------

    def current_username() -> str:
        return session.get("user", "admin")

    def login_required(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if not session.get("user"):
                return jsonify({"error": "Authentication required."}), 401
            return fn(*args, **kwargs)

        return wrapper

    def resolve_contest_year() -> ContestYear:
        requested = (
            request.headers.get("X-Contest-Year")
            or request.args.get("year")
            or session.get("year")
        )
        with db_manager.get_master_session() as msession:
            year_obj = None
            if requested:
                year_obj = msession.execute(
                    select(ContestYear).where(ContestYear.label == str(requested))
                ).scalar_one_or_none()
            if not year_obj:
                year_obj = msession.execute(
                    select(ContestYear)
                    .where(ContestYear.status == "active")
                    .order_by(ContestYear.id.desc())
                ).scalar_one_or_none()
            if not year_obj:
                year_obj = msession.execute(
                    select(ContestYear).order_by(ContestYear.id.desc())
                ).scalar_one_or_none()
            if not year_obj:
                raise ValueError("No contest year configured.")
            session["year"] = year_obj.label
            return year_obj

    def with_year_db(write: bool = False):
        def decorator(fn):
            @wraps(fn)
            @login_required
            def wrapper(*args, **kwargs):
                try:
                    year_obj = resolve_contest_year()
                except ValueError as exc:
                    return jsonify({"error": str(exc)}), 400

                if write and year_obj.status == "archived":
                    return (
                        jsonify(
                            {
                                "error": (
                                    f"Contest year '{year_obj.label}' is archived (read-only). "
                                    "Unarchive it in the Year Admin tab before making changes."
                                )
                            }
                        ),
                        403,
                    )

                g.contest_year = year_obj
                with db_manager.get_session(year_obj.db_name) as ysession:
                    g.ysession = ysession
                    return fn(*args, **kwargs)

            return wrapper

        return decorator

    def enrich_exams(ysession) -> List[Dict[str, Any]]:
        exams = ysession.execute(select(Exam).order_by(Exam.exam_date.asc().nulls_last(), Exam.exam_code.asc())).scalars().all()
        cat_rows = ysession.execute(select(ExamCategory)).scalars().all()
        qual_rows = ysession.execute(select(ExamQualifier)).scalars().all()
        reg_rows = ysession.execute(select(ExamRegistration)).scalars().all()
        res_rows = ysession.execute(select(ExamResult)).scalars().all()

        cat_map: Dict[str, List[str]] = {}
        for r in cat_rows:
            cat_map.setdefault(r.exam_code, []).append(r.category_code)

        qual_map: Dict[str, List[str]] = {}
        for r in qual_rows:
            qual_map.setdefault(r.target_exam_code, []).append(r.source_exam_code)

        reg_count_map: Dict[str, int] = {}
        for r in reg_rows:
            reg_count_map[r.exam_code] = reg_count_map.get(r.exam_code, 0) + 1

        scored_count_map: Dict[str, int] = {}
        pass_count_map: Dict[str, int] = {}
        fail_count_map: Dict[str, int] = {}
        for r in res_rows:
            if r.score is not None:
                scored_count_map[r.exam_code] = scored_count_map.get(r.exam_code, 0) + 1
            if r.is_pass is True:
                pass_count_map[r.exam_code] = pass_count_map.get(r.exam_code, 0) + 1
            elif r.is_pass is False:
                fail_count_map[r.exam_code] = fail_count_map.get(r.exam_code, 0) + 1

        output = []
        for ex in exams:
            reg_c = reg_count_map.get(ex.exam_code, 0)
            scored_c = scored_count_map.get(ex.exam_code, 0)
            d = ex.to_dict(
                categories=sorted(cat_map.get(ex.exam_code, [])),
                qualifiers=sorted(qual_map.get(ex.exam_code, [])),
            )
            d["registered_count"] = reg_c
            d["scored_count"] = scored_c
            d["missing_score_count"] = max(0, reg_c - scored_c)
            d["pass_count"] = pass_count_map.get(ex.exam_code, 0)
            d["fail_count"] = fail_count_map.get(ex.exam_code, 0)
            d["all_scores_entered"] = reg_c > 0 and scored_c == reg_c
            d["ready_to_confirm"] = reg_c > 0 and scored_c == reg_c and not ex.is_locked
            output.append(d)
        return output

    # -----------------------------------------------------------------
    # Static Frontend Entry
    # -----------------------------------------------------------------

    @app.route("/")
    def index():
        return send_from_directory(app.static_folder, "index.html")

    # -----------------------------------------------------------------
    # Auth Endpoints
    # -----------------------------------------------------------------

    @app.route("/api/auth/login", methods=["POST"])
    def api_login():
        data = request.get_json(silent=True) or {}
        username = (data.get("username") or "").strip()
        password = data.get("password") or ""

        if not username or not password:
            return jsonify({"error": "Username and password are required."}), 400

        with db_manager.get_master_session() as msession:
            user = msession.execute(
                select(AppUser).where(AppUser.username == username)
            ).scalar_one_or_none()
            if not user or not check_password_hash(user.password_hash, password):
                return jsonify({"error": "Invalid username or password."}), 401

            session["user"] = user.username
            years = msession.execute(
                select(ContestYear).order_by(ContestYear.id.desc())
            ).scalars().all()
            if years and not session.get("year"):
                active = next((y for y in years if y.status == "active"), years[0])
                session["year"] = active.label

            return jsonify(
                {
                    "authenticated": True,
                    "username": user.username,
                    "current_year": session.get("year"),
                    "years": [y.to_dict() for y in years],
                }
            )

    @app.route("/api/auth/logout", methods=["POST"])
    def api_logout():
        session.clear()
        return jsonify({"authenticated": False})

    @app.route("/api/auth/me", methods=["GET"])
    def api_me():
        user = session.get("user")
        if not user:
            return jsonify({"authenticated": False, "username": None, "years": []})

        with db_manager.get_master_session() as msession:
            years = msession.execute(
                select(ContestYear).order_by(ContestYear.id.desc())
            ).scalars().all()
            current_label = session.get("year")
            if years and (not current_label or not any(y.label == current_label for y in years)):
                active = next((y for y in years if y.status == "active"), years[0])
                current_label = active.label
                session["year"] = current_label

            return jsonify(
                {
                    "authenticated": True,
                    "username": user,
                    "current_year": current_label,
                    "years": [y.to_dict() for y in years],
                }
            )

    @app.route("/api/auth/password", methods=["POST"])
    @login_required
    def api_change_password():
        data = request.get_json(silent=True) or {}
        current_pw = data.get("current_password") or ""
        new_pw = data.get("new_password") or ""

        if len(new_pw) < 6:
            return jsonify({"error": "New password must be at least 6 characters."}), 400

        with db_manager.get_master_session() as msession:
            user = msession.execute(
                select(AppUser).where(AppUser.username == current_username())
            ).scalar_one_or_none()
            if not user or not check_password_hash(user.password_hash, current_pw):
                return jsonify({"error": "Current password is incorrect."}), 400

            user.password_hash = generate_password_hash(new_pw)
            msession.commit()
            return jsonify({"message": "Password updated successfully."})

    # -----------------------------------------------------------------
    # Contest Year Admin Endpoints
    # -----------------------------------------------------------------

    @app.route("/api/years", methods=["GET"])
    @login_required
    def api_list_years():
        with db_manager.get_master_session() as msession:
            years = msession.execute(
                select(ContestYear).order_by(ContestYear.id.desc())
            ).scalars().all()
            result = []
            for yr in years:
                info = yr.to_dict()
                try:
                    with db_manager.get_session(yr.db_name) as ysession:
                        info["center_count"] = ysession.scalar(select(func.count()).select_from(Center)) or 0
                        info["student_count"] = ysession.scalar(select(func.count()).select_from(Student)) or 0
                        info["exam_count"] = ysession.scalar(select(func.count()).select_from(Exam)) or 0
                        info["registration_count"] = ysession.scalar(select(func.count()).select_from(ExamRegistration)) or 0
                        info["result_count"] = ysession.scalar(select(func.count()).select_from(ExamResult)) or 0
                except Exception:
                    info["center_count"] = 0
                    info["student_count"] = 0
                    info["exam_count"] = 0
                    info["registration_count"] = 0
                    info["result_count"] = 0
                result.append(info)
            return jsonify({"years": result, "current_year": session.get("year")})

    @app.route("/api/years", methods=["POST"])
    @login_required
    def api_create_year():
        data = request.get_json(silent=True) or {}
        label = (data.get("label") or "").strip()
        clone_from_label = (data.get("clone_centers_from") or "").strip()

        if not label or not re.match(r"^[a-zA-Z0-9_\-\s]{3,32}$", label):
            return jsonify({"error": "Provide a valid year label (e.g. 2027-2028)."}), 400

        db_name = sanitize_year_to_dbname(label)

        with db_manager.get_master_session() as msession:
            existing = msession.execute(
                select(ContestYear).where(
                    (ContestYear.label == label) | (ContestYear.db_name == db_name)
                )
            ).scalar_one_or_none()
            if existing:
                return jsonify({"error": f"Contest year '{label}' already exists."}), 400

            clone_db_name = None
            if clone_from_label:
                src_year = msession.execute(
                    select(ContestYear).where(ContestYear.label == clone_from_label)
                ).scalar_one_or_none()
                if src_year:
                    clone_db_name = src_year.db_name

            new_year = ContestYear(label=label, db_name=db_name, status="active")
            msession.add(new_year)
            msession.commit()

            db_manager.init_year_db(db_name, clone_centers_from_db=clone_db_name)
            session["year"] = new_year.label

            with db_manager.get_session(db_name) as ysession:
                record_audit(
                    ysession,
                    current_username(),
                    "CREATE_YEAR",
                    "contest_year",
                    label,
                    old_value=None,
                    new_value={"label": label, "db_name": db_name, "cloned_centers_from": clone_from_label or None},
                )
                ysession.commit()

            return jsonify({"year": new_year.to_dict(), "current_year": new_year.label}), 201

    @app.route("/api/years/select", methods=["POST"])
    @login_required
    def api_select_year():
        data = request.get_json(silent=True) or {}
        label = (data.get("label") or "").strip()
        with db_manager.get_master_session() as msession:
            yr = msession.execute(
                select(ContestYear).where(ContestYear.label == label)
            ).scalar_one_or_none()
            if not yr:
                return jsonify({"error": f"Contest year '{label}' not found."}), 404
            session["year"] = yr.label
            return jsonify({"current_year": yr.label, "year": yr.to_dict()})

    @app.route("/api/years/<int:year_id>", methods=["PATCH"])
    @login_required
    def api_update_year_status(year_id: int):
        data = request.get_json(silent=True) or {}
        status = (data.get("status") or "").strip().lower()
        if status not in ("active", "archived"):
            return jsonify({"error": "Status must be 'active' or 'archived'."}), 400

        with db_manager.get_master_session() as msession:
            yr = msession.get(ContestYear, year_id)
            if not yr:
                return jsonify({"error": "Contest year not found."}), 404
            old_status = yr.status
            yr.status = status
            msession.commit()

            with db_manager.get_session(yr.db_name) as ysession:
                record_audit(
                    ysession,
                    current_username(),
                    "UPDATE_YEAR_STATUS",
                    "contest_year",
                    yr.label,
                    old_value={"status": old_status},
                    new_value={"status": status},
                )
                ysession.commit()

            return jsonify({"year": yr.to_dict()})

    # -----------------------------------------------------------------
    # Bootstrap / Year Overview Endpoint
    # -----------------------------------------------------------------

    @app.route("/api/bootstrap", methods=["GET"])
    @with_year_db(write=False)
    def api_bootstrap():
        ysession = g.ysession
        categories = [
            c.to_dict()
            for c in ysession.execute(select(Category).order_by(Category.code)).scalars().all()
        ]
        centers = [
            c.to_dict()
            for c in ysession.execute(select(Center).order_by(Center.center_code)).scalars().all()
        ]
        center_map = {c["center_code"]: c["center_name"] for c in centers}
        category_map = {c["code"]: c["name"] for c in categories}

        students = [
            s.to_dict(center_map=center_map, category_map=category_map)
            for s in ysession.execute(select(Student).order_by(Student.student_code)).scalars().all()
        ]
        exams = enrich_exams(ysession)

        reg_count = ysession.scalar(select(func.count()).select_from(ExamRegistration)) or 0
        res_count = ysession.scalar(select(func.count()).select_from(ExamResult)) or 0

        return jsonify(
            {
                "year": g.contest_year.to_dict(),
                "categories": categories,
                "centers": centers,
                "students": students,
                "exams": exams,
                "summary": {
                    "centers": len(centers),
                    "students": len(students),
                    "exams": len(exams),
                    "exam_registrations": reg_count,
                    "exam_results": res_count,
                },
            }
        )

    # -----------------------------------------------------------------
    # Centers CRUD
    # -----------------------------------------------------------------

    @app.route("/api/centers", methods=["GET"])
    @with_year_db(write=False)
    def api_get_centers():
        ysession = g.ysession
        centers = ysession.execute(select(Center).order_by(Center.center_code)).scalars().all()
        stu_counts = dict(
            ysession.execute(
                select(Student.registered_center_code, func.count(Student.student_code)).group_by(
                    Student.registered_center_code
                )
            ).all()
        )
        sit_counts = dict(
            ysession.execute(
                select(
                    ExamRegistration.sitting_center_code,
                    func.count(ExamRegistration.student_code),
                ).group_by(ExamRegistration.sitting_center_code)
            ).all()
        )

        out = []
        for c in centers:
            d = c.to_dict()
            d["registered_students_count"] = stu_counts.get(c.center_code, 0)
            d["exam_sittings_count"] = sit_counts.get(c.center_code, 0)
            out.append(d)
        return jsonify({"centers": out})

    @app.route("/api/centers", methods=["POST"])
    @with_year_db(write=True)
    def api_create_center():
        ysession = g.ysession
        data = request.get_json(silent=True) or {}
        center_code = (data.get("center_code") or "").strip()
        center_name = (data.get("center_name") or "").strip()
        notes = (data.get("notes") or "").strip()

        if not center_code or not center_name:
            return jsonify({"error": "center_code and center_name are required."}), 400

        if ysession.get(Center, center_code):
            return jsonify({"error": f"Center code '{center_code}' already exists."}), 400

        center = Center(center_code=center_code, center_name=center_name, notes=notes)
        ysession.add(center)
        record_audit(
            ysession,
            current_username(),
            "CREATE",
            "center",
            center_code,
            old_value=None,
            new_value=center.to_dict(),
        )
        ysession.commit()
        return jsonify({"center": center.to_dict()}), 201

    @app.route("/api/centers/<path:center_code>", methods=["PUT"])
    @with_year_db(write=True)
    def api_update_center(center_code: str):
        ysession = g.ysession
        center = ysession.get(Center, center_code)
        if not center:
            return jsonify({"error": f"Center '{center_code}' not found."}), 404

        data = request.get_json(silent=True) or {}
        center_name = (data.get("center_name") or "").strip()
        notes = (data.get("notes") or "").strip()
        if not center_name:
            return jsonify({"error": "center_name is required."}), 400

        old_val = center.to_dict()
        center.center_name = center_name
        center.notes = notes
        new_val = center.to_dict()

        record_audit(
            ysession,
            current_username(),
            "UPDATE",
            "center",
            center_code,
            old_value=old_val,
            new_value=new_val,
        )
        ysession.commit()
        return jsonify({"center": new_val})

    @app.route("/api/centers/<path:center_code>", methods=["DELETE"])
    @with_year_db(write=True)
    def api_delete_center(center_code: str):
        ysession = g.ysession
        center = ysession.get(Center, center_code)
        if not center:
            return jsonify({"error": f"Center '{center_code}' not found."}), 404

        stu_ref = ysession.scalar(
            select(func.count()).select_from(Student).where(Student.registered_center_code == center_code)
        )
        reg_ref = ysession.scalar(
            select(func.count())
            .select_from(ExamRegistration)
            .where(ExamRegistration.sitting_center_code == center_code)
        )
        if stu_ref or reg_ref:
            return (
                jsonify(
                    {
                        "error": (
                            f"Cannot delete center '{center_code}' because it is referenced by "
                            f"{stu_ref} student(s) and {reg_ref} exam sitting(s)."
                        )
                    }
                ),
                400,
            )

        old_val = center.to_dict()
        ysession.delete(center)
        record_audit(
            ysession,
            current_username(),
            "DELETE",
            "center",
            center_code,
            old_value=old_val,
            new_value=None,
        )
        ysession.commit()
        return jsonify({"deleted": center_code})

    # -----------------------------------------------------------------
    # Students CRUD
    # -----------------------------------------------------------------

    @app.route("/api/students", methods=["GET"])
    @with_year_db(write=False)
    def api_get_students():
        ysession = g.ysession
        category_code = (request.args.get("category_code") or "").strip()
        center_code = (request.args.get("registered_center_code") or "").strip()
        q = (request.args.get("q") or "").strip().lower()

        center_map = {
            c.center_code: c.center_name
            for c in ysession.execute(select(Center)).scalars().all()
        }
        category_map = {
            c.code: c.name
            for c in ysession.execute(select(Category)).scalars().all()
        }

        stmt = select(Student).order_by(Student.student_code)
        if category_code:
            stmt = stmt.where(Student.category_code == category_code)
        if center_code:
            stmt = stmt.where(Student.registered_center_code == center_code)

        students = ysession.execute(stmt).scalars().all()
        out = []
        for s in students:
            d = s.to_dict(center_map=center_map, category_map=category_map)
            if q:
                haystack = f"{d['student_code']} {d['student_name']} {d['id_card']} {d['registered_center_code']}".lower()
                if q not in haystack:
                    continue
            out.append(d)
        return jsonify({"students": out})

    @app.route("/api/students", methods=["POST"])
    @with_year_db(write=True)
    def api_create_student():
        ysession = g.ysession
        data = request.get_json(silent=True) or {}
        student_code = (data.get("student_code") or "").strip()
        student_name = (data.get("student_name") or "").strip()
        category_code = (data.get("category_code") or "").strip().upper()
        registered_center_code = (data.get("registered_center_code") or "").strip()
        id_card = (data.get("id_card") or "").strip()

        if not student_code or not student_name or not category_code or not registered_center_code:
            return (
                jsonify(
                    {
                        "error": "student_code, student_name, category_code, and registered_center_code are required."
                    }
                ),
                400,
            )

        if ysession.get(Student, student_code):
            return jsonify({"error": f"Student code '{student_code}' already exists."}), 400

        if not ysession.get(Category, category_code):
            return jsonify({"error": f"Invalid category '{category_code}'."}), 400

        if not ysession.get(Center, registered_center_code):
            return jsonify({"error": f"Center '{registered_center_code}' does not exist."}), 400

        try:
            dob = parse_date(data.get("dob"))
        except ValueError:
            return jsonify({"error": "Invalid DOB date format (expected YYYY-MM-DD)."}), 400

        student = Student(
            student_code=student_code,
            student_name=student_name,
            category_code=category_code,
            registered_center_code=registered_center_code,
            id_card=id_card,
            dob=dob,
        )
        ysession.add(student)
        record_audit(
            ysession,
            current_username(),
            "CREATE",
            "student",
            student_code,
            old_value=None,
            new_value=student.to_dict(),
        )
        ysession.commit()
        return jsonify({"student": student.to_dict()}), 201

    @app.route("/api/students/<path:student_code>", methods=["PUT"])
    @with_year_db(write=True)
    def api_update_student(student_code: str):
        ysession = g.ysession
        student = ysession.get(Student, student_code)
        if not student:
            return jsonify({"error": f"Student '{student_code}' not found."}), 404

        data = request.get_json(silent=True) or {}
        student_name = (data.get("student_name") or "").strip()
        category_code = (data.get("category_code") or "").strip().upper()
        registered_center_code = (data.get("registered_center_code") or "").strip()
        id_card = (data.get("id_card") or "").strip()

        if not student_name or not category_code or not registered_center_code:
            return (
                jsonify(
                    {"error": "student_name, category_code, and registered_center_code are required."}
                ),
                400,
            )

        if not ysession.get(Category, category_code):
            return jsonify({"error": f"Invalid category '{category_code}'."}), 400

        if not ysession.get(Center, registered_center_code):
            return jsonify({"error": f"Center '{registered_center_code}' does not exist."}), 400

        try:
            dob = parse_date(data.get("dob"))
        except ValueError:
            return jsonify({"error": "Invalid DOB date format (expected YYYY-MM-DD)."}), 400

        old_val = student.to_dict()
        student.student_name = student_name
        student.category_code = category_code
        student.registered_center_code = registered_center_code
        student.id_card = id_card
        student.dob = dob
        new_val = student.to_dict()

        record_audit(
            ysession,
            current_username(),
            "UPDATE",
            "student",
            student_code,
            old_value=old_val,
            new_value=new_val,
        )
        ysession.commit()
        return jsonify({"student": new_val})

    @app.route("/api/students/<path:student_code>", methods=["DELETE"])
    @with_year_db(write=True)
    def api_delete_student(student_code: str):
        ysession = g.ysession
        student = ysession.get(Student, student_code)
        if not student:
            return jsonify({"error": f"Student '{student_code}' not found."}), 404

        reg_count = ysession.scalar(
            select(func.count())
            .select_from(ExamRegistration)
            .where(ExamRegistration.student_code == student_code)
        )
        if reg_count:
            return (
                jsonify(
                    {
                        "error": (
                            f"Cannot delete student '{student_code}' because they are registered in "
                            f"{reg_count} exam(s). Remove their exam registration first."
                        )
                    }
                ),
                400,
            )

        old_val = student.to_dict()
        ysession.delete(student)
        record_audit(
            ysession,
            current_username(),
            "DELETE",
            "student",
            student_code,
            old_value=old_val,
            new_value=None,
        )
        ysession.commit()
        return jsonify({"deleted": student_code})

    # -----------------------------------------------------------------
    # Exams Metadata CRUD
    # -----------------------------------------------------------------

    @app.route("/api/exams", methods=["GET"])
    @with_year_db(write=False)
    def api_get_exams():
        return jsonify({"exams": enrich_exams(g.ysession)})

    @app.route("/api/exams", methods=["POST"])
    @with_year_db(write=True)
    def api_create_exam():
        ysession = g.ysession
        data = request.get_json(silent=True) or {}
        exam_code = (data.get("exam_code") or "").strip()
        exam_name = (data.get("exam_name") or "").strip()
        categories = [str(c).strip().upper() for c in (data.get("categories") or []) if str(c).strip()]
        qualifiers = [str(q).strip() for q in (data.get("qualifiers") or []) if str(q).strip()]
        pass_operator = (data.get("pass_operator") or ">=").strip()

        if not exam_code or not exam_name:
            return jsonify({"error": "exam_code and exam_name are required."}), 400
        if not categories:
            return jsonify({"error": "Select at least one target category for the exam."}), 400
        if pass_operator not in (">=", ">"):
            return jsonify({"error": "pass_operator must be '>=' or '>'."}), 400
        if ysession.get(Exam, exam_code):
            return jsonify({"error": f"Exam code '{exam_code}' already exists."}), 400

        for cat_code in categories:
            if not ysession.get(Category, cat_code):
                return jsonify({"error": f"Invalid category '{cat_code}'."}), 400

        for q_code in qualifiers:
            if q_code == exam_code:
                return jsonify({"error": "An exam cannot be its own qualifier."}), 400
            if not ysession.get(Exam, q_code):
                return jsonify({"error": f"Qualifier exam '{q_code}' does not exist."}), 400

        try:
            exam_date = parse_date(data.get("exam_date"))
            exam_end_date = parse_date(data.get("exam_end_date"))
            max_mark = parse_decimal(data.get("max_mark", 100), "max_mark", allow_none=False)
            cutoff_mark = parse_decimal(data.get("cutoff_mark"), "cutoff_mark", allow_none=True)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400

        if max_mark is not None and max_mark <= 0:
            return jsonify({"error": "max_mark must be greater than 0."}), 400
        if cutoff_mark is not None and (cutoff_mark < 0 or cutoff_mark > max_mark):
            return jsonify({"error": "cutoff_mark must be between 0 and max_mark."}), 400
        if exam_date and exam_end_date and exam_end_date < exam_date:
            return jsonify({"error": "exam_end_date cannot be earlier than exam_date."}), 400

        exam = Exam(
            exam_code=exam_code,
            exam_name=exam_name,
            exam_date=exam_date,
            exam_end_date=exam_end_date,
            max_mark=max_mark,
            cutoff_mark=cutoff_mark,
            pass_operator=pass_operator,
            pass_confirmed=False,
            is_locked=False,
        )
        ysession.add(exam)
        ysession.flush()

        for cat_code in sorted(set(categories)):
            ysession.add(ExamCategory(exam_code=exam_code, category_code=cat_code))

        for q_code in sorted(set(qualifiers)):
            ysession.add(ExamQualifier(target_exam_code=exam_code, source_exam_code=q_code))

        new_dict = exam.to_dict(categories=sorted(set(categories)), qualifiers=sorted(set(qualifiers)))
        record_audit(
            ysession,
            current_username(),
            "CREATE",
            "exam",
            exam_code,
            old_value=None,
            new_value=new_dict,
        )
        ysession.commit()
        return jsonify({"exam": new_dict}), 201

    @app.route("/api/exams/<path:exam_code>", methods=["PUT"])
    @with_year_db(write=True)
    def api_update_exam(exam_code: str):
        ysession = g.ysession
        exam = ysession.get(Exam, exam_code)
        if not exam:
            return jsonify({"error": f"Exam '{exam_code}' not found."}), 404

        if exam.is_locked:
            return (
                jsonify(
                    {
                        "error": (
                            f"Exam '{exam_code}' is locked after pass/fail confirmation. "
                            "Unlock it in the Enter Results tab before modifying metadata."
                        )
                    }
                ),
                400,
            )

        data = request.get_json(silent=True) or {}
        exam_name = (data.get("exam_name") or "").strip()
        categories = [str(c).strip().upper() for c in (data.get("categories") or []) if str(c).strip()]
        qualifiers = [str(q).strip() for q in (data.get("qualifiers") or []) if str(q).strip()]
        pass_operator = (data.get("pass_operator") or exam.pass_operator or ">=").strip()

        if not exam_name:
            return jsonify({"error": "exam_name is required."}), 400
        if not categories:
            return jsonify({"error": "Select at least one target category for the exam."}), 400
        if pass_operator not in (">=", ">"):
            return jsonify({"error": "pass_operator must be '>=' or '>'."}), 400

        for cat_code in categories:
            if not ysession.get(Category, cat_code):
                return jsonify({"error": f"Invalid category '{cat_code}'."}), 400

        for q_code in qualifiers:
            if q_code == exam_code:
                return jsonify({"error": "An exam cannot be its own qualifier."}), 400
            if not ysession.get(Exam, q_code):
                return jsonify({"error": f"Qualifier exam '{q_code}' does not exist."}), 400

        try:
            exam_date = parse_date(data.get("exam_date"))
            exam_end_date = parse_date(data.get("exam_end_date"))
            max_mark = parse_decimal(data.get("max_mark", exam.max_mark), "max_mark", allow_none=False)
            cutoff_mark = parse_decimal(data.get("cutoff_mark"), "cutoff_mark", allow_none=True)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400

        if max_mark <= 0:
            return jsonify({"error": "max_mark must be greater than 0."}), 400
        if cutoff_mark is not None and (cutoff_mark < 0 or cutoff_mark > max_mark):
            return jsonify({"error": "cutoff_mark must be between 0 and max_mark."}), 400
        if exam_date and exam_end_date and exam_end_date < exam_date:
            return jsonify({"error": "exam_end_date cannot be earlier than exam_date."}), 400

        old_cats = [
            r.category_code
            for r in ysession.execute(
                select(ExamCategory).where(ExamCategory.exam_code == exam_code)
            ).scalars().all()
        ]
        old_quals = [
            r.source_exam_code
            for r in ysession.execute(
                select(ExamQualifier).where(ExamQualifier.target_exam_code == exam_code)
            ).scalars().all()
        ]
        old_dict = exam.to_dict(categories=sorted(old_cats), qualifiers=sorted(old_quals))

        exam.exam_name = exam_name
        exam.exam_date = exam_date
        exam.exam_end_date = exam_end_date
        exam.max_mark = max_mark
        exam.cutoff_mark = cutoff_mark
        exam.pass_operator = pass_operator

        ysession.execute(delete(ExamCategory).where(ExamCategory.exam_code == exam_code))
        for cat_code in sorted(set(categories)):
            ysession.add(ExamCategory(exam_code=exam_code, category_code=cat_code))

        ysession.execute(delete(ExamQualifier).where(ExamQualifier.target_exam_code == exam_code))
        for q_code in sorted(set(qualifiers)):
            ysession.add(ExamQualifier(target_exam_code=exam_code, source_exam_code=q_code))

        new_dict = exam.to_dict(categories=sorted(set(categories)), qualifiers=sorted(set(qualifiers)))
        record_audit(
            ysession,
            current_username(),
            "UPDATE",
            "exam",
            exam_code,
            old_value=old_dict,
            new_value=new_dict,
        )
        ysession.commit()
        return jsonify({"exam": new_dict})

    @app.route("/api/exams/<path:exam_code>", methods=["DELETE"])
    @with_year_db(write=True)
    def api_delete_exam(exam_code: str):
        ysession = g.ysession
        exam = ysession.get(Exam, exam_code)
        if not exam:
            return jsonify({"error": f"Exam '{exam_code}' not found."}), 404

        if exam.is_locked:
            return jsonify({"error": f"Exam '{exam_code}' is locked. Unlock it before deleting."}), 400

        dep_qual = ysession.scalar(
            select(func.count())
            .select_from(ExamQualifier)
            .where(ExamQualifier.source_exam_code == exam_code)
        )
        if dep_qual:
            return (
                jsonify(
                    {
                        "error": (
                            f"Cannot delete exam '{exam_code}' because another exam uses it as a qualifier."
                        )
                    }
                ),
                400,
            )

        reg_count = ysession.scalar(
            select(func.count())
            .select_from(ExamRegistration)
            .where(ExamRegistration.exam_code == exam_code)
        )
        if reg_count:
            return (
                jsonify(
                    {
                        "error": (
                            f"Cannot delete exam '{exam_code}' because {reg_count} student(s) are registered for it."
                        )
                    }
                ),
                400,
            )

        old_val = exam.to_dict()
        ysession.execute(delete(ExamCategory).where(ExamCategory.exam_code == exam_code))
        ysession.execute(delete(ExamQualifier).where(ExamQualifier.target_exam_code == exam_code))
        ysession.delete(exam)
        record_audit(
            ysession,
            current_username(),
            "DELETE",
            "exam",
            exam_code,
            old_value=old_val,
            new_value=None,
        )
        ysession.commit()
        return jsonify({"deleted": exam_code})

    # -----------------------------------------------------------------
    # Exam Selection & Registration Endpoints
    # -----------------------------------------------------------------

    def compute_selection_pools(ysession, exam_code: str) -> Tuple[Dict[str, Any], List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]], List[str]]:
        exam = ysession.get(Exam, exam_code)
        if not exam:
            raise ValueError(f"Exam '{exam_code}' not found.")

        target_categories = [
            r.category_code
            for r in ysession.execute(
                select(ExamCategory).where(ExamCategory.exam_code == exam_code)
            ).scalars().all()
        ]
        qualifiers = [
            r.source_exam_code
            for r in ysession.execute(
                select(ExamQualifier).where(ExamQualifier.target_exam_code == exam_code)
            ).scalars().all()
        ]

        center_map = {
            c.center_code: c.center_name
            for c in ysession.execute(select(Center)).scalars().all()
        }
        category_map = {
            c.code: c.name
            for c in ysession.execute(select(Category)).scalars().all()
        }
        all_students = {
            s.student_code: s
            for s in ysession.execute(select(Student).order_by(Student.student_code)).scalars().all()
        }

        existing_regs = ysession.execute(
            select(ExamRegistration)
            .where(ExamRegistration.exam_code == exam_code)
            .order_by(ExamRegistration.student_code)
        ).scalars().all()
        existing_results = {
            r.student_code: r
            for r in ysession.execute(
                select(ExamResult).where(ExamResult.exam_code == exam_code)
            ).scalars().all()
        }
        registered_codes = {r.student_code for r in existing_regs}

        unconfirmed_qualifiers: List[str] = []
        qualifier_results_by_student: Dict[str, List[Dict[str, Any]]] = {}
        passed_qualifier_students = set()

        if qualifiers:
            for q_code in qualifiers:
                q_exam = ysession.get(Exam, q_code)
                if q_exam and not q_exam.pass_confirmed:
                    unconfirmed_qualifiers.append(q_code)

            q_results = ysession.execute(
                select(ExamResult).where(ExamResult.exam_code.in_(qualifiers))
            ).scalars().all()
            q_exams_map = {
                e.exam_code: e
                for e in ysession.execute(select(Exam).where(Exam.exam_code.in_(qualifiers))).scalars().all()
            }
            for qr in q_results:
                q_ex = q_exams_map.get(qr.exam_code)
                qualifier_results_by_student.setdefault(qr.student_code, []).append(
                    {
                        "exam_code": qr.exam_code,
                        "exam_name": q_ex.exam_name if q_ex else qr.exam_code,
                        "score": float(qr.score) if qr.score is not None else None,
                        "cutoff_mark": float(q_ex.cutoff_mark) if q_ex and q_ex.cutoff_mark is not None else None,
                        "is_pass": qr.is_pass,
                    }
                )
                if qr.is_pass is True:
                    passed_qualifier_students.add(qr.student_code)

        registered_list: List[Dict[str, Any]] = []
        for reg in existing_regs:
            stu = all_students.get(reg.student_code)
            res = existing_results.get(reg.student_code)
            registered_list.append(
                {
                    "exam_code": reg.exam_code,
                    "student_code": reg.student_code,
                    "student_name": stu.student_name if stu else reg.student_code,
                    "category_code": stu.category_code if stu else "",
                    "category_name": category_map.get(stu.category_code, stu.category_code) if stu else "",
                    "registered_center_code": stu.registered_center_code if stu else "",
                    "registered_center_name": center_map.get(stu.registered_center_code, "") if stu else "",
                    "sitting_center_code": reg.sitting_center_code,
                    "sitting_center_name": center_map.get(reg.sitting_center_code, ""),
                    "selection_type": reg.selection_type,
                    "qualified_via": qualifier_results_by_student.get(reg.student_code, []),
                    "score": float(res.score) if res and res.score is not None else None,
                    "is_pass": res.is_pass if res else None,
                    "created_at": reg.created_at.isoformat() if reg.created_at else None,
                }
            )

        eligible_list: List[Dict[str, Any]] = []
        override_list: List[Dict[str, Any]] = []

        for s_code, stu in all_students.items():
            if s_code in registered_codes:
                continue

            in_target_cat = (not target_categories) or (stu.category_code in target_categories)
            s_dict = stu.to_dict(center_map=center_map, category_map=category_map)
            s_dict["qualified_via"] = qualifier_results_by_student.get(s_code, [])

            if not qualifiers:
                if in_target_cat:
                    s_dict["qualification_reason"] = f"Category {stu.category_code} (First Round)"
                    eligible_list.append(s_dict)
                else:
                    s_dict["qualification_reason"] = f"Out-of-category ({stu.category_code})"
                    override_list.append(s_dict)
            else:
                if in_target_cat and s_code in passed_qualifier_students:
                    passing_badges = [
                        f"{q['exam_code']}: {q['score']}"
                        for q in s_dict["qualified_via"]
                        if q.get("is_pass") is True
                    ]
                    s_dict["qualification_reason"] = "Passed " + ", ".join(passing_badges)
                    eligible_list.append(s_dict)
                else:
                    if s_dict["qualified_via"]:
                        scores_str = ", ".join(
                            f"{q['exam_code']}: {q['score'] if q['score'] is not None else 'N/A'}"
                            for q in s_dict["qualified_via"]
                        )
                        s_dict["qualification_reason"] = f"Did not meet cutoff ({scores_str})"
                    else:
                        s_dict["qualification_reason"] = f"No qualifier result ({stu.category_code})"
                    override_list.append(s_dict)

        exam_dict = exam.to_dict(categories=sorted(target_categories), qualifiers=sorted(qualifiers))
        return exam_dict, registered_list, eligible_list, override_list, unconfirmed_qualifiers

    @app.route("/api/exams/<path:exam_code>/selection", methods=["GET"])
    @with_year_db(write=False)
    def api_get_exam_selection(exam_code: str):
        try:
            exam_dict, registered_list, eligible_list, override_list, unconfirmed = compute_selection_pools(
                g.ysession, exam_code
            )
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 404

        return jsonify(
            {
                "exam": exam_dict,
                "registered": registered_list,
                "eligible": eligible_list,
                "override_candidates": override_list,
                "unconfirmed_qualifiers": unconfirmed,
            }
        )

    @app.route("/api/exams/<path:exam_code>/registrations", methods=["POST"])
    @with_year_db(write=True)
    def api_register_students_for_exam(exam_code: str):
        ysession = g.ysession
        exam = ysession.get(Exam, exam_code)
        if not exam:
            return jsonify({"error": f"Exam '{exam_code}' not found."}), 404
        if exam.is_locked:
            return jsonify({"error": f"Exam '{exam_code}' is locked. Unlock it before changing registrations."}), 400

        data = request.get_json(silent=True) or {}
        items = data.get("items")
        if not items:
            if data.get("student_code"):
                items = [data]
            else:
                return jsonify({"error": "Provide student_code or items list."}), 400

        _, _, eligible_list, _, _ = compute_selection_pools(ysession, exam_code)
        eligible_codes = {e["student_code"] for e in eligible_list}

        created = []
        for item in items:
            student_code = (item.get("student_code") or "").strip()
            sitting_center_code = (item.get("sitting_center_code") or "").strip()
            allow_override = bool(item.get("allow_override", True))

            stu = ysession.get(Student, student_code)
            if not stu:
                return jsonify({"error": f"Student '{student_code}' does not exist."}), 400

            if not sitting_center_code:
                sitting_center_code = stu.registered_center_code

            if not ysession.get(Center, sitting_center_code):
                return jsonify({"error": f"Sitting center '{sitting_center_code}' does not exist."}), 400

            existing = ysession.get(ExamRegistration, (exam_code, student_code))
            if existing:
                continue

            is_qualified = student_code in eligible_codes
            if not is_qualified and not allow_override:
                return (
                    jsonify(
                        {
                            "error": f"Student '{student_code}' did not pass the qualifier cutoff and override was not enabled."
                        }
                    ),
                    400,
                )

            selection_type = "qualified" if is_qualified else "override"
            reg = ExamRegistration(
                exam_code=exam_code,
                student_code=student_code,
                sitting_center_code=sitting_center_code,
                selection_type=selection_type,
            )
            ysession.add(reg)
            created.append(
                {
                    "exam_code": exam_code,
                    "student_code": student_code,
                    "sitting_center_code": sitting_center_code,
                    "selection_type": selection_type,
                }
            )
            record_audit(
                ysession,
                current_username(),
                "SELECT_STUDENT" if is_qualified else "OVERRIDE_SELECT",
                "exam_registration",
                f"{exam_code}:{student_code}",
                old_value=None,
                new_value={
                    "exam_code": exam_code,
                    "student_code": student_code,
                    "sitting_center_code": sitting_center_code,
                    "selection_type": selection_type,
                },
            )

        ysession.commit()
        return jsonify({"registered": created, "count": len(created)}), 201

    @app.route("/api/exams/<path:exam_code>/registrations/<path:student_code>", methods=["PUT"])
    @with_year_db(write=True)
    def api_update_exam_registration(exam_code: str, student_code: str):
        ysession = g.ysession
        exam = ysession.get(Exam, exam_code)
        if not exam:
            return jsonify({"error": f"Exam '{exam_code}' not found."}), 404
        if exam.is_locked:
            return jsonify({"error": f"Exam '{exam_code}' is locked."}), 400

        reg = ysession.get(ExamRegistration, (exam_code, student_code))
        if not reg:
            return jsonify({"error": "Exam registration not found."}), 404

        data = request.get_json(silent=True) or {}
        sitting_center_code = (data.get("sitting_center_code") or "").strip()
        if not sitting_center_code or not ysession.get(Center, sitting_center_code):
            return jsonify({"error": f"Valid sitting_center_code is required."}), 400

        old_center = reg.sitting_center_code
        reg.sitting_center_code = sitting_center_code
        record_audit(
            ysession,
            current_username(),
            "UPDATE",
            "exam_registration",
            f"{exam_code}:{student_code}",
            old_value={"sitting_center_code": old_center},
            new_value={"sitting_center_code": sitting_center_code},
        )
        ysession.commit()
        return jsonify(
            {
                "registration": {
                    "exam_code": exam_code,
                    "student_code": student_code,
                    "sitting_center_code": sitting_center_code,
                    "selection_type": reg.selection_type,
                }
            }
        )

    @app.route("/api/exams/<path:exam_code>/registrations/<path:student_code>", methods=["DELETE"])
    @with_year_db(write=True)
    def api_delete_exam_registration(exam_code: str, student_code: str):
        ysession = g.ysession
        exam = ysession.get(Exam, exam_code)
        if not exam:
            return jsonify({"error": f"Exam '{exam_code}' not found."}), 404
        if exam.is_locked:
            return jsonify({"error": f"Exam '{exam_code}' is locked. Unlock it first."}), 400

        reg = ysession.get(ExamRegistration, (exam_code, student_code))
        if not reg:
            return jsonify({"error": "Exam registration not found."}), 404

        res = ysession.get(ExamResult, (exam_code, student_code))
        if res:
            ysession.delete(res)

        old_val = {
            "exam_code": reg.exam_code,
            "student_code": reg.student_code,
            "sitting_center_code": reg.sitting_center_code,
            "selection_type": reg.selection_type,
        }
        ysession.delete(reg)
        record_audit(
            ysession,
            current_username(),
            "DELETE",
            "exam_registration",
            f"{exam_code}:{student_code}",
            old_value=old_val,
            new_value=None,
        )
        ysession.commit()
        return jsonify({"deleted": f"{exam_code}:{student_code}"})

    # -----------------------------------------------------------------
    # Exam Results, Pass/Fail Confirmation & Lock Endpoints
    # -----------------------------------------------------------------

    @app.route("/api/exams/<path:exam_code>/results", methods=["GET"])
    @with_year_db(write=False)
    def api_get_exam_results(exam_code: str):
        ysession = g.ysession
        exam = ysession.get(Exam, exam_code)
        if not exam:
            return jsonify({"error": f"Exam '{exam_code}' not found."}), 404

        target_cats = [
            r.category_code
            for r in ysession.execute(select(ExamCategory).where(ExamCategory.exam_code == exam_code)).scalars().all()
        ]
        qualifiers = [
            r.source_exam_code
            for r in ysession.execute(select(ExamQualifier).where(ExamQualifier.target_exam_code == exam_code)).scalars().all()
        ]
        center_map = {c.center_code: c.center_name for c in ysession.execute(select(Center)).scalars().all()}
        category_map = {c.code: c.name for c in ysession.execute(select(Category)).scalars().all()}
        students_map = {s.student_code: s for s in ysession.execute(select(Student)).scalars().all()}

        regs = ysession.execute(
            select(ExamRegistration)
            .where(ExamRegistration.exam_code == exam_code)
            .order_by(ExamRegistration.student_code)
        ).scalars().all()
        results_map = {
            r.student_code: r
            for r in ysession.execute(
                select(ExamResult).where(ExamResult.exam_code == exam_code)
            ).scalars().all()
        }

        rows = []
        scored_count = 0
        pass_count = 0
        fail_count = 0
        for reg in regs:
            stu = students_map.get(reg.student_code)
            res = results_map.get(reg.student_code)
            score_val = float(res.score) if res and res.score is not None else None
            if score_val is not None:
                scored_count += 1
            if res and res.is_pass is True:
                pass_count += 1
            elif res and res.is_pass is False:
                fail_count += 1

            rows.append(
                {
                    "exam_code": exam_code,
                    "student_code": reg.student_code,
                    "student_name": stu.student_name if stu else reg.student_code,
                    "category_code": stu.category_code if stu else "",
                    "category_name": category_map.get(stu.category_code, stu.category_code) if stu else "",
                    "registered_center_code": stu.registered_center_code if stu else "",
                    "registered_center_name": center_map.get(stu.registered_center_code, "") if stu else "",
                    "sitting_center_code": reg.sitting_center_code,
                    "exam_locationCode": reg.sitting_center_code,
                    "sitting_center_name": center_map.get(reg.sitting_center_code, ""),
                    "selection_type": reg.selection_type,
                    "score": score_val,
                    "is_pass": res.is_pass if res else None,
                    "entered_by": res.entered_by if res else None,
                    "entered_at": res.entered_at.isoformat() if res and res.entered_at else None,
                }
            )

        total_reg = len(regs)
        exam_dict = exam.to_dict(categories=sorted(target_cats), qualifiers=sorted(qualifiers))
        return jsonify(
            {
                "exam": exam_dict,
                "results": rows,
                "summary": {
                    "total_registered": total_reg,
                    "total_scored": scored_count,
                    "missing_scores": max(0, total_reg - scored_count),
                    "all_scores_entered": total_reg > 0 and scored_count == total_reg,
                    "can_confirm": total_reg > 0 and scored_count == total_reg and not exam.is_locked,
                    "pass_count": pass_count,
                    "fail_count": fail_count,
                },
            }
        )

    @app.route("/api/exams/<path:exam_code>/results", methods=["POST"])
    @with_year_db(write=True)
    def api_save_exam_results(exam_code: str):
        ysession = g.ysession
        exam = ysession.get(Exam, exam_code)
        if not exam:
            return jsonify({"error": f"Exam '{exam_code}' not found."}), 404

        if exam.is_locked:
            return (
                jsonify(
                    {
                        "error": (
                            f"Exam '{exam_code}' is locked after confirmation. "
                            "Click 'Unlock Exam for Edits' before modifying scores."
                        )
                    }
                ),
                400,
            )

        data = request.get_json(silent=True) or {}
        items = data.get("items")
        if not items:
            if "student_code" in data:
                items = [data]
            else:
                return jsonify({"error": "Provide score items to save."}), 400

        max_mark = Decimal(str(exam.max_mark))
        saved_count = 0

        for item in items:
            student_code = (item.get("student_code") or "").strip()
            if not student_code:
                continue

            reg = ysession.get(ExamRegistration, (exam_code, student_code))
            if not reg:
                return (
                    jsonify(
                        {
                            "error": f"Student '{student_code}' is not registered for exam '{exam_code}'."
                        }
                    ),
                    400,
                )

            raw_score = item.get("score")
            if raw_score is None or str(raw_score).strip() == "":
                continue

            try:
                score_dec = parse_decimal(raw_score, f"Score for {student_code}", allow_none=False)
            except ValueError as exc:
                return jsonify({"error": str(exc)}), 400

            if score_dec < 0 or score_dec > max_mark:
                return (
                    jsonify(
                        {
                            "error": f"Score for '{student_code}' ({score_dec}) must be between 0 and {max_mark}."
                        }
                    ),
                    400,
                )

            existing = ysession.get(ExamResult, (exam_code, student_code))
            if not existing:
                res = ExamResult(
                    exam_code=exam_code,
                    student_code=student_code,
                    score=score_dec,
                    is_pass=None,
                    entered_by=current_username(),
                    entered_at=utcnow(),
                )
                ysession.add(res)
                record_audit(
                    ysession,
                    current_username(),
                    "ENTER_SCORE",
                    "exam_result",
                    f"{exam_code}:{student_code}",
                    old_value=None,
                    new_value={"score": float(score_dec), "is_pass": None},
                )
                saved_count += 1
            else:
                old_score = float(existing.score) if existing.score is not None else None
                old_pass = existing.is_pass
                if old_score != float(score_dec) or old_pass is not None:
                    existing.score = score_dec
                    existing.is_pass = None
                    existing.entered_by = current_username()
                    existing.entered_at = utcnow()
                    record_audit(
                        ysession,
                        current_username(),
                        "UPDATE_SCORE",
                        "exam_result",
                        f"{exam_code}:{student_code}",
                        old_value={"score": old_score, "is_pass": old_pass},
                        new_value={"score": float(score_dec), "is_pass": None},
                    )
                    saved_count += 1

        exam.pass_confirmed = False
        ysession.commit()
        return jsonify({"saved_count": saved_count, "exam_code": exam_code})

    @app.route("/api/exams/<path:exam_code>/confirm", methods=["POST"])
    @with_year_db(write=True)
    def api_confirm_exam_pass_fail(exam_code: str):
        ysession = g.ysession
        exam = ysession.get(Exam, exam_code)
        if not exam:
            return jsonify({"error": f"Exam '{exam_code}' not found."}), 404

        if exam.is_locked:
            return (
                jsonify(
                    {
                        "error": f"Exam '{exam_code}' is already confirmed and locked. Unlock it first to re-confirm."
                    }
                ),
                400,
            )

        data = request.get_json(silent=True) or {}
        pass_operator = (data.get("pass_operator") or exam.pass_operator or ">=").strip()
        if pass_operator not in (">=", ">"):
            return jsonify({"error": "pass_operator must be '>=' or '>'."}), 400

        if "cutoff_mark" in data and data.get("cutoff_mark") is not None and str(data.get("cutoff_mark")).strip() != "":
            try:
                cutoff_dec = parse_decimal(data.get("cutoff_mark"), "cutoff_mark", allow_none=False)
            except ValueError as exc:
                return jsonify({"error": str(exc)}), 400
            if cutoff_dec < 0 or cutoff_dec > Decimal(str(exam.max_mark)):
                return jsonify({"error": f"cutoff_mark must be between 0 and {exam.max_mark}."}), 400
            exam.cutoff_mark = cutoff_dec

        if exam.cutoff_mark is None:
            return jsonify({"error": "cutoff_mark must be set before confirming pass/fail."}), 400

        regs = ysession.execute(
            select(ExamRegistration).where(ExamRegistration.exam_code == exam_code)
        ).scalars().all()
        if not regs:
            return jsonify({"error": "Cannot confirm an exam with 0 registered students."}), 400

        results_map = {
            r.student_code: r
            for r in ysession.execute(
                select(ExamResult).where(ExamResult.exam_code == exam_code)
            ).scalars().all()
        }

        missing_students = [
            reg.student_code
            for reg in regs
            if reg.student_code not in results_map or results_map[reg.student_code].score is None
        ]
        if missing_students:
            return (
                jsonify(
                    {
                        "error": (
                            f"Cannot confirm pass/fail yet: {len(missing_students)} registered student(s) "
                            f"do not have scores entered ({', '.join(missing_students[:5])})."
                        )
                    }
                ),
                400,
            )

        cutoff_val = Decimal(str(exam.cutoff_mark))
        pass_count = 0
        fail_count = 0

        for reg in regs:
            res = results_map[reg.student_code]
            score_val = Decimal(str(res.score))
            if pass_operator == ">=":
                passed = score_val >= cutoff_val
            else:
                passed = score_val > cutoff_val
            res.is_pass = bool(passed)
            if passed:
                pass_count += 1
            else:
                fail_count += 1

        was_confirmed_before = exam.confirmed_at is not None
        exam.pass_operator = pass_operator
        exam.pass_confirmed = True
        exam.is_locked = True
        exam.confirmed_at = utcnow()
        exam.confirmed_by = current_username()

        record_audit(
            ysession,
            current_username(),
            "RECONFIRM_PASS" if was_confirmed_before else "CONFIRM_PASS",
            "exam",
            exam_code,
            old_value=None,
            new_value={
                "cutoff_mark": float(cutoff_val),
                "pass_operator": pass_operator,
                "pass_count": pass_count,
                "fail_count": fail_count,
                "is_locked": True,
            },
        )
        ysession.commit()
        return jsonify(
            {
                "exam_code": exam_code,
                "pass_operator": pass_operator,
                "cutoff_mark": float(cutoff_val),
                "pass_count": pass_count,
                "fail_count": fail_count,
                "is_locked": True,
                "pass_confirmed": True,
            }
        )

    @app.route("/api/exams/<path:exam_code>/unlock", methods=["POST"])
    @with_year_db(write=True)
    def api_unlock_exam(exam_code: str):
        ysession = g.ysession
        exam = ysession.get(Exam, exam_code)
        if not exam:
            return jsonify({"error": f"Exam '{exam_code}' not found."}), 404

        data = request.get_json(silent=True) or {}
        reason = (data.get("reason") or "Admin unlocked exam for score/registration edits").strip()

        exam.is_locked = False
        exam.pass_confirmed = False
        record_audit(
            ysession,
            current_username(),
            "UNLOCK_EXAM",
            "exam",
            exam_code,
            old_value={"is_locked": True, "pass_confirmed": True},
            new_value={"is_locked": False, "pass_confirmed": False, "reason": reason},
        )
        ysession.commit()
        return jsonify({"exam_code": exam_code, "is_locked": False, "pass_confirmed": False})

    # -----------------------------------------------------------------
    # View Tab (Tabulator Data Views & Merit Lists)
    # -----------------------------------------------------------------

    def build_exam_results_view(
        ysession,
        exam_code_filter: str = "",
        center_code_filter: str = "",
        category_code_filter: str = "",
        center_basis: str = "sitting",
    ) -> List[Dict[str, Any]]:
        center_map = {c.center_code: c.center_name for c in ysession.execute(select(Center)).scalars().all()}
        category_map = {c.code: c.name for c in ysession.execute(select(Category)).scalars().all()}
        students_map = {s.student_code: s for s in ysession.execute(select(Student)).scalars().all()}
        exams_map = {e.exam_code: e for e in ysession.execute(select(Exam)).scalars().all()}

        stmt = select(ExamRegistration)
        if exam_code_filter:
            stmt = stmt.where(ExamRegistration.exam_code == exam_code_filter)
        regs = ysession.execute(stmt).scalars().all()

        res_stmt = select(ExamResult)
        if exam_code_filter:
            res_stmt = res_stmt.where(ExamResult.exam_code == exam_code_filter)
        res_map = {(r.exam_code, r.student_code): r for r in ysession.execute(res_stmt).scalars().all()}

        # Group by exam to compute dense merit rank
        by_exam: Dict[str, List[Dict[str, Any]]] = {}
        for reg in regs:
            stu = students_map.get(reg.student_code)
            ex = exams_map.get(reg.exam_code)
            res = res_map.get((reg.exam_code, reg.student_code))
            if not stu or not ex:
                continue

            if category_code_filter and stu.category_code != category_code_filter:
                continue

            target_center = reg.sitting_center_code if center_basis == "sitting" else stu.registered_center_code
            if center_code_filter and target_center != center_code_filter:
                continue

            score_num = float(res.score) if res and res.score is not None else None
            pass_status = (
                "PASS"
                if (res and res.is_pass is True)
                else ("FAIL" if (res and res.is_pass is False) else "PENDING")
            )

            row = {
                "exam_code": reg.exam_code,
                "exam_name": ex.exam_name,
                "exam_date": ex.exam_date.isoformat() if ex.exam_date else "",
                "student_code": reg.student_code,
                "student_name": stu.student_name,
                "category_code": stu.category_code,
                "category_name": category_map.get(stu.category_code, stu.category_code),
                "registered_center_code": stu.registered_center_code,
                "registered_center_name": center_map.get(stu.registered_center_code, ""),
                "exam_locationCode": reg.sitting_center_code,
                "sitting_center_code": reg.sitting_center_code,
                "sitting_center_name": center_map.get(reg.sitting_center_code, ""),
                "selection_type": reg.selection_type,
                "Exam_Score": score_num,
                "score": score_num,
                "max_mark": float(ex.max_mark) if ex.max_mark is not None else 100.0,
                "cutoff_mark": float(ex.cutoff_mark) if ex.cutoff_mark is not None else None,
                "exam_pass": res.is_pass if res else None,
                "pass_status": pass_status,
                "id_card": stu.id_card or "",
                "dob": stu.dob.isoformat() if stu.dob else "",
            }
            by_exam.setdefault(reg.exam_code, []).append(row)

        final_rows: List[Dict[str, Any]] = []
        for ex_code, items in by_exam.items():
            items.sort(
                key=lambda x: (
                    x["score"] is not None,
                    x["score"] if x["score"] is not None else -1e9,
                ),
                reverse=True,
            )
            last_score = object()
            current_rank = 0
            for idx, item in enumerate(items, start=1):
                if item["score"] is None:
                    item["rank"] = None
                else:
                    if item["score"] != last_score:
                        current_rank = idx
                        last_score = item["score"]
                    item["rank"] = current_rank
                final_rows.append(item)

        return final_rows

    @app.route("/api/views/table/<string:table_name>", methods=["GET"])
    @with_year_db(write=False)
    def api_get_table_view(table_name: str):
        ysession = g.ysession
        exam_code = (request.args.get("exam_code") or "").strip()
        center_code = (request.args.get("center_code") or "").strip()
        category_code = (request.args.get("category_code") or "").strip()
        center_basis = (request.args.get("center_basis") or "sitting").strip()

        if table_name == "student_registration":
            center_map = {c.center_code: c.center_name for c in ysession.execute(select(Center)).scalars().all()}
            category_map = {c.code: c.name for c in ysession.execute(select(Category)).scalars().all()}
            stmt = select(Student).order_by(Student.student_code)
            if category_code:
                stmt = stmt.where(Student.category_code == category_code)
            if center_code:
                stmt = stmt.where(Student.registered_center_code == center_code)
            rows = [s.to_dict(center_map=center_map, category_map=category_map) for s in ysession.execute(stmt).scalars().all()]
            return jsonify({"table": table_name, "rows": rows})

        if table_name == "center_registration":
            centers = ysession.execute(select(Center).order_by(Center.center_code)).scalars().all()
            stu_counts = dict(
                ysession.execute(
                    select(Student.registered_center_code, func.count(Student.student_code)).group_by(
                        Student.registered_center_code
                    )
                ).all()
            )
            sit_counts = dict(
                ysession.execute(
                    select(ExamRegistration.sitting_center_code, func.count(ExamRegistration.student_code)).group_by(
                        ExamRegistration.sitting_center_code
                    )
                ).all()
            )
            rows = []
            for c in centers:
                if center_code and c.center_code != center_code:
                    continue
                d = c.to_dict()
                d["registered_students_count"] = stu_counts.get(c.center_code, 0)
                d["exam_sittings_count"] = sit_counts.get(c.center_code, 0)
                rows.append(d)
            return jsonify({"table": table_name, "rows": rows})

        if table_name == "exam_metadata":
            rows = enrich_exams(ysession)
            if exam_code:
                rows = [r for r in rows if r["exam_code"] == exam_code]
            if category_code:
                rows = [r for r in rows if category_code in r["categories"]]
            return jsonify({"table": table_name, "rows": rows})

        if table_name in ("exam_results", "exam_registration"):
            rows = build_exam_results_view(
                ysession,
                exam_code_filter=exam_code,
                center_code_filter=center_code,
                category_code_filter=category_code,
                center_basis=center_basis,
            )
            return jsonify({"table": table_name, "rows": rows})

        if table_name == "master_overview":
            center_map = {c.center_code: c.center_name for c in ysession.execute(select(Center)).scalars().all()}
            category_map = {c.code: c.name for c in ysession.execute(select(Category)).scalars().all()}
            students = ysession.execute(select(Student).order_by(Student.student_code)).scalars().all()
            regs = ysession.execute(select(ExamRegistration)).scalars().all()
            results = {
                (r.exam_code, r.student_code): r
                for r in ysession.execute(select(ExamResult)).scalars().all()
            }
            exams_by_stu: Dict[str, List[str]] = {}
            latest_status_by_stu: Dict[str, str] = {}
            for reg in regs:
                res = results.get((reg.exam_code, reg.student_code))
                score_txt = f"{float(res.score)}" if (res and res.score is not None) else "unscored"
                pass_txt = (
                    "PASS"
                    if (res and res.is_pass is True)
                    else ("FAIL" if (res and res.is_pass is False) else "PENDING")
                )
                exams_by_stu.setdefault(reg.student_code, []).append(
                    f"{reg.exam_code} @ {reg.sitting_center_code} ({score_txt}, {pass_txt})"
                )
                latest_status_by_stu[reg.student_code] = f"{reg.exam_code}: {pass_txt}"

            rows = []
            for s in students:
                if category_code and s.category_code != category_code:
                    continue
                if center_code and s.registered_center_code != center_code:
                    continue
                d = s.to_dict(center_map=center_map, category_map=category_map)
                d["exams_summary"] = " | ".join(exams_by_stu.get(s.student_code, [])) or "No exams yet"
                d["latest_outcome"] = latest_status_by_stu.get(s.student_code, "Registered")
                rows.append(d)
            return jsonify({"table": table_name, "rows": rows})

        return jsonify({"error": f"Unknown table view '{table_name}'."}), 400

    # -----------------------------------------------------------------
    # CSV & ZIP per School / Center Export Endpoints
    # -----------------------------------------------------------------

    def format_rows_to_csv(rows: List[Dict[str, Any]], mode: str = "results") -> str:
        buf = io.StringIO()
        writer = csv.writer(buf)
        if mode == "registration":
            writer.writerow(
                [
                    "exam_code",
                    "exam_name",
                    "exam_date",
                    "student_code",
                    "student_name",
                    "category",
                    "registered_center_code",
                    "registered_center_name",
                    "exam_locationCode",
                    "sitting_center_name",
                    "selection_type",
                    "ID_card",
                    "DOB",
                ]
            )
            for r in rows:
                writer.writerow(
                    [
                        r["exam_code"],
                        r["exam_name"],
                        r["exam_date"],
                        r["student_code"],
                        r["student_name"],
                        r["category_code"],
                        r["registered_center_code"],
                        r["registered_center_name"],
                        r["exam_locationCode"],
                        r["sitting_center_name"],
                        r["selection_type"],
                        r["id_card"],
                        r["dob"],
                    ]
                )
        else:
            writer.writerow(
                [
                    "rank",
                    "exam_code",
                    "exam_name",
                    "Student_code",
                    "student_name",
                    "category",
                    "registered_center_code",
                    "registered_center_name",
                    "exam_locationCode",
                    "sitting_center_name",
                    "Exam_Score",
                    "max_mark",
                    "cut_off_mark",
                    "exam_pass",
                    "pass_status",
                ]
            )
            for r in rows:
                writer.writerow(
                    [
                        r["rank"] if r["rank"] is not None else "",
                        r["exam_code"],
                        r["exam_name"],
                        r["student_code"],
                        r["student_name"],
                        r["category_code"],
                        r["registered_center_code"],
                        r["registered_center_name"],
                        r["exam_locationCode"],
                        r["sitting_center_name"],
                        r["Exam_Score"] if r["Exam_Score"] is not None else "",
                        r["max_mark"],
                        r["cutoff_mark"] if r["cutoff_mark"] is not None else "",
                        r["exam_pass"] if r["exam_pass"] is not None else "",
                        r["pass_status"],
                    ]
                )
        return buf.getvalue()

    @app.route("/api/export/school-csv", methods=["GET"])
    @with_year_db(write=False)
    def api_export_school_csv():
        exam_code = (request.args.get("exam_code") or "").strip()
        center_code = (request.args.get("center_code") or "").strip()
        center_basis = (request.args.get("center_basis") or "sitting").strip()
        mode = (request.args.get("mode") or "results").strip()

        rows = build_exam_results_view(
            g.ysession,
            exam_code_filter=exam_code,
            center_code_filter=center_code,
            center_basis=center_basis,
        )
        csv_text = format_rows_to_csv(rows, mode=mode)
        safe_exam = re.sub(r"[^a-zA-Z0-9_\-]", "_", exam_code or "all_exams")
        safe_center = re.sub(r"[^a-zA-Z0-9_\-]", "_", center_code or "all_schools")
        filename = f"MOMC_{g.contest_year.label}_{safe_exam}_{safe_center}_{mode}.csv"

        return Response(
            csv_text,
            mimetype="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.route("/api/export/all-schools-zip", methods=["GET"])
    @with_year_db(write=False)
    def api_export_all_schools_zip():
        exam_code = (request.args.get("exam_code") or "").strip()
        center_basis = (request.args.get("center_basis") or "sitting").strip()
        mode = (request.args.get("mode") or "results").strip()

        rows = build_exam_results_view(
            g.ysession,
            exam_code_filter=exam_code,
            center_basis=center_basis,
        )

        grouped: Dict[str, List[Dict[str, Any]]] = {}
        for r in rows:
            c_code = r["sitting_center_code"] if center_basis == "sitting" else r["registered_center_code"]
            grouped.setdefault(c_code or "UNASSIGNED", []).append(r)

        mem_zip = io.BytesIO()
        safe_exam = re.sub(r"[^a-zA-Z0-9_\-]", "_", exam_code or "all_exams")
        with zipfile.ZipFile(mem_zip, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(
                f"_ALL_SCHOOLS_{safe_exam}_{mode}.csv",
                format_rows_to_csv(rows, mode=mode),
            )
            for c_code, school_rows in sorted(grouped.items()):
                safe_c = re.sub(r"[^a-zA-Z0-9_\-]", "_", c_code)
                zf.writestr(
                    f"school_{safe_c}_{safe_exam}_{mode}.csv",
                    format_rows_to_csv(school_rows, mode=mode),
                )

        mem_zip.seek(0)
        zip_filename = f"MOMC_{g.contest_year.label}_{safe_exam}_schools_{mode}.zip"
        return Response(
            mem_zip.getvalue(),
            mimetype="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{zip_filename}"'},
        )

    # -----------------------------------------------------------------
    # Audit Log Endpoint
    # -----------------------------------------------------------------

    @app.route("/api/audit", methods=["GET"])
    @with_year_db(write=False)
    def api_get_audit():
        ysession = g.ysession
        entity = (request.args.get("entity") or "").strip()
        limit = min(int(request.args.get("limit", 200)), 1000)

        stmt = select(AuditLog).order_by(AuditLog.id.desc()).limit(limit)
        if entity:
            stmt = stmt.where(AuditLog.entity == entity)

        logs = [a.to_dict() for a in ysession.execute(stmt).scalars().all()]
        return jsonify({"audit_logs": logs})

    return app


app = create_app()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5050))
    app.run(host="0.0.0.0", port=port, debug=False)
