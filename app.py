"""Local Flask application for lecture, course, and school summaries."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import re
import secrets
from typing import Any

from flask import (
    Flask,
    abort,
    flash,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from werkzeug.utils import secure_filename

from backend_tools.LectureJsonGenerator import generate_lecture_json
from backend_tools.aggregation import (
    aggregate_course as _aggregate_course_data,
    aggregate_school as _aggregate_school_data,
)
from backend_tools.local_store import LocalStore, utc_now
from backend_tools.normalizer import (
    bloom_level_description,
    canonical_bloom_level,
)
from backend_tools.web_reports import render_pdf


_DEMO_USERS = {
    "demo-admin": {"name": "Demo Administrator", "role": "admin"},
    "demo-lecturer": {"name": "Demo Lecturer", "role": "lecturer"},
    "demo-lecturer-2": {"name": "Demo Lecturer 2", "role": "lecturer"},
}
_ALLOWED_EXTENSIONS = {
    ".pdf",
    ".docx",
    ".pptx",
    ".txt",
    ".png",
    ".jpg",
    ".jpeg",
    ".tif",
    ".tiff",
    ".bmp",
    ".gif",
    ".webp",
}
_BLOOM_ORDER = ("Remember", "Understand", "Apply", "Analyze", "Evaluate", "Create")
_BLOOM_RANK = {level.casefold(): rank for rank, level in enumerate(_BLOOM_ORDER)}
_BLOOM_VERBS = {
    "Remember": {
        "define", "identify", "label", "list", "name", "recall", "recognize",
        "state",
    },
    "Understand": {
        "classify", "describe", "discuss", "explain", "interpret", "summarize",
    },
    "Apply": {
        "apply", "calculate", "demonstrate", "implement", "operate", "solve",
        "use",
    },
    "Analyze": {
        "analyze", "analyse", "compare", "contrast", "differentiate", "examine",
        "organize", "relate",
    },
    "Evaluate": {
        "assess", "argue", "critique", "defend", "evaluate", "justify",
    },
    "Create": {
        "build", "compose", "construct", "create", "design", "develop",
        "formulate", "generate", "produce",
    },
}


def _split_lines(value: str) -> list[str]:
    return [line.strip() for line in value.splitlines() if line.strip()]


def _outcome_bloom_level(outcome: str) -> str | None:
    """Utility: Infer a Bloom level from the first recognized action verb.

    Input: A topic, subtopic, or learning-outcome description.
    Output: The matched Bloom level, or None when no mapped verb is present.
    """
    words = re.findall(r"[a-z]+", outcome.casefold())
    for word in words[:12]:
        candidates = {word}
        if word.endswith("ing"):
            stem = word[:-3]
            candidates.update({stem, f"{stem}e", stem[:-1], f"{stem[:-1]}e"})
        elif word.endswith("ed"):
            stem = word[:-2]
            candidates.update(
                {stem, f"{stem}e", stem[:-1], f"{stem[:-1]}e", f"{stem[:-1]}y"}
            )
        elif word.endswith("ies"):
            candidates.add(f"{word[:-3]}y")
        elif word.endswith("s"):
            candidates.add(word[:-1])
        for level, verbs in _BLOOM_VERBS.items():
            if candidates.intersection(verbs):
                return level
    return None


def _alignment(
    topics: list[dict[str, Any]], 
    bloom_level: Any, 
    learning_outcomes: list[str] | None = None  # Add learning_outcomes parameter
) -> dict[str, Any]:
    selected_rank = (
        _BLOOM_RANK.get(bloom_level.casefold())
        if isinstance(bloom_level, str)
        else None
    )
    items: list[dict[str, Any]] = []

    # 1. Assess Learning Outcomes (Primary Target)
    if learning_outcomes:
        for outcome_index, outcome in enumerate(learning_outcomes):
            if not isinstance(outcome, str):
                continue
            inferred_level = _outcome_bloom_level(outcome)
            if selected_rank is None:
                alignment = "target_not_set"
            elif inferred_level is None:
                alignment = "unassessed"
            else:
                inferred_rank = _BLOOM_RANK[inferred_level.casefold()]
                alignment = (
                    "below_target"
                    if inferred_rank < selected_rank
                    else "above_target"
                    if inferred_rank > selected_rank
                    else "aligned"
                )
            items.append(
                {
                    "kind": "outcome",
                    "topic_index": None,
                    "subtopic_index": outcome_index,
                    "description": outcome,
                    "inferred_level": inferred_level,
                    "alignment": alignment,
                }
            )

    # 2. Assess Topics & Subtopics
    for topic_index, topic in enumerate(topics):
        topic_name = topic.get("topic")
        if not isinstance(topic_name, str):
            continue
        descriptions = [("topic", topic_name, None)]
        descriptions.extend(
            ("subtopic", subtopic, subtopic_index)
            for subtopic_index, subtopic in enumerate(topic.get("subtopics", []))
            if isinstance(subtopic, str)
        )
        for kind, description, subtopic_index in descriptions:
            inferred_level = _outcome_bloom_level(description)
            if selected_rank is None:
                alignment = "target_not_set"
            elif inferred_level is None:
                alignment = "unassessed"
            else:
                inferred_rank = _BLOOM_RANK[inferred_level.casefold()]
                alignment = (
                    "below_target"
                    if inferred_rank < selected_rank
                    else "above_target"
                    if inferred_rank > selected_rank
                    else "aligned"
                )
            items.append(
                {
                    "kind": kind,
                    "topic_index": topic_index,
                    "subtopic_index": subtopic_index,
                    "description": description,
                    "inferred_level": inferred_level,
                    "alignment": alignment,
                }
            )

    assessed = [
        item for item in items
        if item["alignment"] in {"aligned", "below_target", "above_target"}
    ]
    aligned_count = sum(item["alignment"] == "aligned" for item in assessed)
    percent = round(aligned_count * 100 / len(assessed)) if assessed else None
    is_aligned = bool(assessed) and aligned_count == len(assessed)

    if selected_rank is None:
        notes = "Set an intended Bloom level to assess alignment."
    elif not assessed:
        notes = (
            "No outcome, topic, or subtopic contains a recognized Bloom action verb, "
            "so alignment could not be estimated."
        )
    else:
        notes = (
            f"{aligned_count} of {len(assessed)} assessable items match the intended "
            f"{bloom_level} level exactly ({percent}%). This action-verb heuristic requires lecturer review."
        )

    return {
        "is_aligned": is_aligned,
        "alignment_percent": percent,
        "aligned_items": aligned_count,
        "assessed_items": len(assessed),
        "items": items,
        "alignment_notes": notes,
    }


def _lecture_summary(outline: dict[str, Any]) -> str:
    topics = [
        topic["topic"]
        for topic in outline.get("topics", [])
        if isinstance(topic, dict) and isinstance(topic.get("topic"), str)
    ]
    if topics:
        return "This lecture covers " + "; ".join(topics) + "."
    return "No topics could be established from the lecture source."


def _learning_outcome_origins(outline: dict[str, Any]) -> list[str]:
    """Utility: Label outcomes by whether the lecture source stated them.

    Input: A normalized lecture outline with optional outcome provenance.
    Output: An origin label for each outcome, in the same order.
    """
    raw_provenance = outline.get("provenance")
    provenance_by_field = {
        item["field"]: item
        for item in (raw_provenance if isinstance(raw_provenance, list) else [])
        if isinstance(item, dict)
        and isinstance(item.get("field"), str)
        and item["field"].startswith("learning_outcomes[")
    }
    return [
        "Source-stated"
        if provenance_by_field.get(f"learning_outcomes[{index}]", {}).get("status")
        == "explicit"
        else "Generated"
        for index, _ in enumerate(outline.get("learning_outcomes", []))
    ]


def _node(
    node_type: str,
    name: str,
    code: str | None,
    parent_id: str | None,
    created_by: str,
    assigned_user_ids: list[str],
    metadata: dict[str, Any],
    parsed_data: dict[str, Any],
) -> dict[str, Any]:
    timestamp = utc_now()
    return {
        "_id": LocalStore.new_id(),
        "type": node_type,
        "name": name,
        "code": code,
        "parent_id": parent_id,
        "created_by": created_by,
        "assigned_user_ids": assigned_user_ids,
        "metadata": metadata,
        "parsed_data": parsed_data,
        "generated_pdf_url": None,
        "created_at": timestamp,
        "updated_at": timestamp,
    }


def create_app(data_dir: Path | None = None) -> Flask:
    """Create the Flask app, using local files and no MongoDB connection."""
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=os.environ.get("FLASK_SECRET_KEY") or secrets.token_hex(32),
        MAX_CONTENT_LENGTH=50 * 1024 * 1024,
        DATA_DIR=(
            data_dir
            or Path(
                os.environ.get(
                    "LECTURE_APP_DATA_DIR",
                    Path(__file__).parent / "app_data",
                )
            )
        ).resolve(),
    )
    store = LocalStore(app.config["DATA_DIR"])
    app.extensions["local_store"] = store

    def current_user() -> dict[str, str]:
        user_id = session.get("user_id", "demo-lecturer")
        return _DEMO_USERS.get(user_id, _DEMO_USERS["demo-lecturer"])

    def is_admin() -> bool:
        return current_user()["role"] == "admin"

    def find_node(node_id: str, expected_type: str | None = None) -> dict[str, Any]:
        node = store.get_node(node_id)
        if node is None or (expected_type and node.get("type") != expected_type):
            abort(404)
        return node

    def delete_records(node_ids: set[str]) -> tuple[list[str], list[str]]:
        nodes = [
            node for node in store.list_nodes() if node.get("_id") in node_ids
        ]
        drafts = store.list_drafts()
        removed = store.delete_nodes(node_ids)
        removed_ids = {node.get("_id") for node in removed}
        cleanup_errors: list[str] = []
        ancestors_to_invalidate: dict[str, str] = {}
        for node in removed:
            parent_id = node.get("parent_id")
            if not isinstance(parent_id, str) or parent_id in removed_ids:
                continue
            if node.get("type") == "LECTURE":
                ancestors_to_invalidate[parent_id] = "COURSE"
                parent = store.get_node(parent_id)
                if parent and isinstance(parent.get("parent_id"), str):
                    ancestors_to_invalidate[parent["parent_id"]] = "SCHOOL"
            elif node.get("type") == "COURSE":
                ancestors_to_invalidate[parent_id] = "SCHOOL"

        for node in removed:
            node_id = node.get("_id")
            if not isinstance(node_id, str):
                continue
            for suffix in (".pdf", ".json"):
                try:
                    (store.reports_dir / f"{node_id}{suffix}").unlink(
                        missing_ok=True
                    )
                except OSError as exc:
                    cleanup_errors.append(f"{node_id}{suffix}: {exc}")
            original_file_url = node.get("metadata", {}).get("original_file_url")
            if isinstance(original_file_url, str):
                upload_name = Path(original_file_url.replace("\\", "/")).name
                if upload_name:
                    try:
                        (store.uploads_dir / upload_name).unlink(missing_ok=True)
                    except OSError as exc:
                        cleanup_errors.append(f"{upload_name}: {exc}")

        for draft_id, draft in drafts:
            if draft.get("course_id") not in removed_ids:
                continue
            upload_name = draft.get("upload_filename")
            if isinstance(upload_name, str) and upload_name:
                safe_name = Path(upload_name.replace("\\", "/")).name
                try:
                    (store.uploads_dir / safe_name).unlink(missing_ok=True)
                except OSError as exc:
                    cleanup_errors.append(f"{safe_name}: {exc}")
            try:
                store.delete_draft(draft_id)
            except (OSError, RuntimeError, ValueError) as exc:
                cleanup_errors.append(f"draft {draft_id}: {exc}")

        for ancestor_id, ancestor_type in ancestors_to_invalidate.items():
            ancestor = store.get_node(ancestor_id)
            if ancestor is None or ancestor.get("type") != ancestor_type:
                continue
            parsed_data = dict(ancestor.get("parsed_data", {}))
            metadata = dict(ancestor.get("metadata", {}))
            metadata.pop("summary_json_url", None)
            parsed_data.update(
                {
                    "summary": None,
                    "learning_outcomes": (
                        metadata.get("school_learning_outcomes", [])
                        if ancestor_type == "SCHOOL"
                        else []
                    ),
                    "topics": [],
                }
            )
            if ancestor_type == "SCHOOL":
                parsed_data.pop("school_summary", None)
            else:
                parsed_data.pop("overall_bloom_alignment", None)
            try:
                store.update_node(
                    ancestor_id,
                    {
                        "parsed_data": parsed_data,
                        "metadata": metadata,
                        "generated_pdf_url": None,
                    },
                )
            except (KeyError, RuntimeError) as exc:
                cleanup_errors.append(
                    f"could not invalidate {ancestor_type.lower()} "
                    f"aggregation {ancestor_id}: {exc}"
                )
                continue
            for suffix in (".pdf", ".json"):
                try:
                    (store.reports_dir / f"{ancestor_id}{suffix}").unlink(
                        missing_ok=True
                    )
                except OSError as exc:
                    cleanup_errors.append(f"{ancestor_id}{suffix}: {exc}")

        return [node.get("name", "record") for node in nodes], cleanup_errors

    def accessible_course(course: dict[str, Any]) -> bool:
        return is_admin() or session.get("user_id", "demo-lecturer") in course.get(
            "assigned_user_ids", []
        )

    def lecture_draft(draft_id: str) -> dict[str, Any]:
        if is_admin():
            abort(403)
        try:
            draft = store.get_draft(draft_id)
        except ValueError:
            abort(404)
        if draft is None:
            abort(404)
        if draft.get("created_by") != session.get("user_id", "demo-lecturer"):
            abort(403)
        course_id = draft.get("course_id")
        if course_id:
            course = find_node(course_id, "COURSE")
            if not accessible_course(course):
                abort(403)
        return draft

    def next_course_sequence(course_id: str) -> int:
        sequences = [
            lecture.get("metadata", {}).get("sequence_number")
            for lecture in course_lectures(course_id)
        ]
        numeric_sequences = [
            value
            for value in sequences
            if isinstance(value, int) and not isinstance(value, bool)
        ]
        return max(numeric_sequences, default=0) + 1

    def can_view_lecture(lecture: dict[str, Any]) -> bool:
        user_id = session.get("user_id", "demo-lecturer")
        if lecture.get("created_by") == user_id:
            return True
        parent_id = lecture.get("parent_id")
        if parent_id:
            parent = store.get_node(parent_id)
            return bool(parent and (is_admin() or user_id in parent.get("assigned_user_ids", [])))
        return is_admin()

    def require_csrf() -> None:
        token = session.get("csrf_token")
        supplied = request.form.get("csrf_token", "")
        if not token or not secrets.compare_digest(token, supplied):
            abort(400, description="The form expired. Refresh the page and try again.")

    @app.before_request
    def protect_forms() -> None:
        if request.method == "POST":
            require_csrf()

    @app.context_processor
    def template_values() -> dict[str, Any]:
        if "csrf_token" not in session:
            session["csrf_token"] = secrets.token_urlsafe(32)
        user = current_user()
        return {
            "csrf_token": session["csrf_token"],
            "current_user": user,
            "demo_users": _DEMO_USERS,
            "is_admin": is_admin(),
            "user_name": lambda user_id: _DEMO_USERS.get(
                user_id, {"name": "Unknown user"}
            )["name"],
        }

    @app.errorhandler(413)
    def request_too_large(_: Any) -> tuple[str, int]:
        return (
            render_template(
                "error.html",
                title="Upload too large",
                message="The upload exceeds the 50 MB limit.",
            ),
            413,
        )

    @app.get("/")
    def dashboard() -> str:
        if "user_id" not in session:
            session["user_id"] = "demo-lecturer"
        schools = store.list_nodes("SCHOOL")
        courses = store.list_nodes("COURSE")
        lectures = store.list_nodes("LECTURE")
        user_id = session["user_id"]
        if is_admin():
            visible_schools = schools
            visible_courses = courses
            visible_lectures = lectures
        else:
            visible_courses = [
                course for course in courses if user_id in course.get("assigned_user_ids", [])
            ]
            visible_schools = [
                school
                for school in schools
                if any(course.get("parent_id") == school["_id"] for course in visible_courses)
            ]
            visible_lectures = [
                lecture
                for lecture in lectures
                if lecture.get("created_by") == user_id
                or any(
                    course["_id"] == lecture.get("parent_id")
                    for course in visible_courses
                )
            ]
        return render_template(
            "dashboard.html",
            schools=visible_schools,
            courses=visible_courses,
            lectures=visible_lectures,
            all_courses=courses if is_admin() else visible_courses,
        )

    @app.post("/switch-role")
    def switch_role() -> Any:
        user_id = request.form.get("user_id", "")
        if user_id not in _DEMO_USERS:
            abort(400, description="Choose one of the available demo users.")
        session["user_id"] = user_id
        flash(f"Switched to {_DEMO_USERS[user_id]['name']} demo view.", "success")
        return redirect(url_for("dashboard"))

    @app.post("/schools")
    def create_school() -> Any:
        if not is_admin():
            abort(403)
        name = request.form.get("name", "").strip()
        university_name = request.form.get("university_name", "").strip()
        if not name or not university_name:
            flash("Enter both the university name and school name.", "error")
            return redirect(url_for("dashboard"))
        outcomes = _split_lines(request.form.get("learning_outcomes", ""))
        school = _node(
            "SCHOOL",
            name,
            request.form.get("code", "").strip() or None,
            None,
            session["user_id"],
            [],
            {
                "university_name": university_name,
                "school_learning_outcomes": outcomes,
            },
            {
                "summary": None,
                "learning_outcomes": outcomes,
                "topics": [],
            },
        )
        store.add_node(school)
        flash(f"Created school area: {name}.", "success")
        return redirect(url_for("school_detail", school_id=school["_id"]))

    @app.get("/schools/<school_id>")
    def school_detail(school_id: str) -> str:
        school = find_node(school_id, "SCHOOL")
        if not is_admin():
            abort(403)
        courses = [
            course
            for course in store.list_nodes("COURSE")
            if course.get("parent_id") == school_id
        ]
        return render_template("school.html", school=school, courses=courses)

    @app.post("/schools/<school_id>/delete")
    def delete_school(school_id: str) -> Any:
        if not is_admin():
            abort(403)
        school = find_node(school_id, "SCHOOL")
        course_ids = {
            course["_id"]
            for course in store.list_nodes("COURSE")
            if course.get("parent_id") == school_id
        }
        lecture_ids = {
            lecture["_id"]
            for lecture in store.list_nodes("LECTURE")
            if lecture.get("parent_id") in course_ids
        }
        try:
            deleted_names, cleanup_errors = delete_records(
                {school_id, *course_ids, *lecture_ids}
            )
        except (OSError, RuntimeError, ValueError) as exc:
            flash(f"Could not delete school '{school['name']}': {exc}", "error")
            return redirect(url_for("school_detail", school_id=school_id))
        if cleanup_errors:
            flash(
                "School and related records were deleted, but some associated "
                "files could not be removed: " + "; ".join(cleanup_errors),
                "error",
            )
        else:
            flash(
                f"Deleted school '{school['name']}' and "
                f"{len(deleted_names) - 1} related record(s).",
                "success",
            )
        return redirect(url_for("dashboard"))

    @app.post("/schools/<school_id>/courses")
    def create_course(school_id: str) -> Any:
        if not is_admin():
            abort(403)
        school = find_node(school_id, "SCHOOL")
        name = request.form.get("name", "").strip()
        code = request.form.get("code", "").strip()
        description = request.form.get("description", "").strip()
        assigned_user_ids = [
            user_id
            for user_id in request.form.getlist("assigned_user_ids")
            if user_id in _DEMO_USERS and _DEMO_USERS[user_id]["role"] == "lecturer"
        ]
        if not name or not code or not description or not assigned_user_ids:
            flash(
                "Enter course name, code, description, and assign at least one lecturer.",
                "error",
            )
            return redirect(url_for("school_detail", school_id=school_id))
        course = _node(
            "COURSE",
            name,
            code,
            school["_id"],
            session["user_id"],
            assigned_user_ids,
            {"description": description},
            {"summary": None, "learning_outcomes": [], "topics": []},
        )
        store.add_node(course)
        flash(f"Created course: {code} {name}.", "success")
        return redirect(url_for("course_detail", course_id=course["_id"]))

    @app.get("/courses/<course_id>")
    def course_detail(course_id: str) -> str:
        course = find_node(course_id, "COURSE")
        if not accessible_course(course):
            abort(403)
        school = store.get_node(course.get("parent_id", ""))
        lectures = [
            lecture
            for lecture in store.list_nodes("LECTURE")
            if lecture.get("parent_id") == course_id
        ]
        movable_lectures = [
            lecture
            for lecture in store.list_nodes("LECTURE")
            if is_admin()
            or (
                lecture.get("created_by") == session.get("user_id", "demo-lecturer")
                and not lecture.get("parent_id")
            )
        ]
        return render_template(
            "course.html",
            course=course,
            school=school,
            lectures=lectures,
            movable_lectures=movable_lectures,
        )

    @app.post("/courses/<course_id>/delete")
    def delete_course(course_id: str) -> Any:
        if not is_admin():
            abort(403)
        course = find_node(course_id, "COURSE")
        parent_school_id = course.get("parent_id")
        lecture_ids = {
            lecture["_id"]
            for lecture in store.list_nodes("LECTURE")
            if lecture.get("parent_id") == course_id
        }
        try:
            _, cleanup_errors = delete_records({course_id, *lecture_ids})
        except (OSError, RuntimeError, ValueError) as exc:
            flash(f"Could not delete course '{course['name']}': {exc}", "error")
            return redirect(url_for("course_detail", course_id=course_id))
        if cleanup_errors:
            flash(
                f"Course '{course['name']}' and its records were deleted, but "
                "some associated files could not be removed: "
                + "; ".join(cleanup_errors),
                "error",
            )
        else:
            flash(
                f"Deleted course '{course['name']}' and "
                f"{len(lecture_ids)} lecture(s).",
                "success",
            )
        if parent_school_id:
            return redirect(url_for("school_detail", school_id=parent_school_id))
        return redirect(url_for("dashboard"))

    @app.post("/lectures/upload")
    def upload_lecture() -> Any:
        if is_admin():
            abort(403)
        uploaded_files = [
            item
            for item in request.files.getlist("files")
            if item.filename
        ]
        if not uploaded_files:
            legacy_file = request.files.get("file")
            if legacy_file is not None and legacy_file.filename:
                uploaded_files = [legacy_file]
        if not uploaded_files:
            flash("Choose a lecture file to upload.", "error")
            return redirect(url_for("dashboard"))
        named_files: list[tuple[Any, str, str]] = []
        for uploaded_file in uploaded_files:
            original_name = secure_filename(uploaded_file.filename or "")
            suffix = Path(original_name).suffix.lower()
            if not original_name or suffix not in _ALLOWED_EXTENSIONS:
                flash(
                    f"Unsupported file type for '{uploaded_file.filename}'. "
                    "Upload a PDF, DOCX, PPTX, TXT, or supported image.",
                    "error",
                )
                return redirect(url_for("dashboard"))
            named_files.append((uploaded_file, original_name, suffix))

        course_id = request.form.get("course_id", "").strip() or None
        course = find_node(course_id, "COURSE") if course_id else None
        if course and not accessible_course(course):
            abort(403)

        allow_remote = request.form.get("allow_remote") == "on"
        course_description = (
            course.get("metadata", {}).get("description", "")
            if course
            else request.form.get("course_description", "").strip()
        )
        batch_id = LocalStore.new_id() if len(named_files) > 1 else None
        created_drafts: list[tuple[str, Path]] = []
        try:
            for index, (uploaded_file, original_name, suffix) in enumerate(
                named_files, start=1
            ):
                draft_id = LocalStore.new_id()
                upload_path = store.uploads_dir / f"{draft_id}{suffix}"
                created_drafts.append((draft_id, upload_path))
                uploaded_file.save(upload_path)
                outline = generate_lecture_json(
                    upload_path,
                    model=os.environ.get("OPENROUTER_MODEL"),
                    allow_remote=allow_remote,
                    debug_output_path=(
                        store.reports_dir / f"{draft_id}_generation_debug.json"
                    ),
                )
                outline["source_document"] = original_name
                store.add_draft(
                    draft_id,
                    {
                        "created_by": session.get("user_id", "demo-lecturer"),
                        "created_at": utc_now(),
                        "upload_filename": upload_path.name,
                        "source_filename": original_name,
                        "course_id": course_id,
                        "course_description": course_description,
                        "outline": outline,
                        "batch_id": batch_id,
                        "batch_index": index,
                        "batch_count": len(named_files),
                    },
                )
        except (FileNotFoundError, OSError, RuntimeError, ValueError) as exc:
            cleanup_errors: list[str] = []
            for draft_id, upload_path in created_drafts:
                try:
                    upload_path.unlink(missing_ok=True)
                    store.delete_draft(draft_id)
                except (OSError, RuntimeError, ValueError) as cleanup_exc:
                    cleanup_errors.append(str(cleanup_exc))
            message = str(exc)
            if cleanup_errors:
                message += " Some temporary uploads could not be removed: " + "; ".join(
                    cleanup_errors
                )
            flash(message, "error")
            return redirect(url_for("dashboard"))

        first_draft_id = created_drafts[0][0]
        if len(created_drafts) > 1:
            flash(
                f"Generated {len(created_drafts)} lecture summaries. Review each "
                "summary to finish the batch.",
                "success",
            )
        return redirect(url_for("lecture_outcomes", draft_id=first_draft_id))

    @app.route("/lectures/drafts/<draft_id>/outcomes", methods=["GET", "POST"])
    def lecture_outcomes(draft_id: str) -> Any:
        draft = lecture_draft(draft_id)
        outline = copy.deepcopy(draft["outline"])
        batch_index = draft.get("batch_index")
        batch_count = draft.get("batch_count")
        if request.method == "GET":
            return render_template(
                "lecture_outcomes.html",
                draft_id=draft_id,
                draft=draft,
                outline=outline,
                batch_index=batch_index,
                batch_count=batch_count,
                outcome_origins=_learning_outcome_origins(outline),
                error=None,
            )

        json_path: Path | None = None
        pdf_path: Path | None = None
        try:
            outcome_origins = _learning_outcome_origins(outline)
            outcome_mode = (
                "mixed"
                if "Source-stated" in outcome_origins and "Generated" in outcome_origins
                else "source-stated"
                if "Source-stated" in outcome_origins
                else "generated"
            )
            course_id = draft.get("course_id")
            course = find_node(course_id, "COURSE") if course_id else None
            upload_path = store.uploads_dir / draft["upload_filename"]
            if not upload_path.is_file():
                raise FileNotFoundError(
                    "The uploaded lecture file is no longer available. "
                    "Please upload it again."
                )
            lecture_id = draft_id
            json_path = store.reports_dir / f"{lecture_id}.json"
            pdf_path = store.reports_dir / f"{lecture_id}.pdf"
            original_name = draft["source_filename"]
            course_description = draft.get("course_description", "").strip()
            if not course_description:
                course_description = "Course description not provided."
            bloom_level = outline.get("bloom_level")
            if not isinstance(bloom_level, dict):
                raise ValueError("The generated Bloom level must be an object.")
            bloom_level["level"] = canonical_bloom_level(bloom_level.get("level"))
            bloom_level["bloom_description"] = bloom_level_description(
                bloom_level.get("level")
            )
            alignment = _alignment(
                outline["topics"],
                bloom_level.get("level"),
                learning_outcomes=outline.get("learning_outcomes"),
            )
            if (
                isinstance(outcome_origins, list)
                and outcome_origins
                and all(origin == "Generated" for origin in outcome_origins)
            ):
                alignment["alignment_percent"] = None
                alignment["is_aligned"] = False
                alignment["alignment_notes"] = (
                    "Generated learning outcomes are not source-stated, so Bloom alignment could not be estimated."
                )
            elif (
                isinstance(outline.get("learning_outcomes"), list)
                and outline["learning_outcomes"]
                and alignment.get("alignment_percent") is not None
                and alignment.get("assessed_items") == 0
            ):
                alignment["alignment_percent"] = None
                alignment["is_aligned"] = False
                alignment["alignment_notes"] = (
                    "No learning outcome, topic, or subtopic contains a recognized Bloom action verb, "
                    "so alignment could not be estimated."
                )
            topic_blocks = [
                {
                    "topic_name": item["topic"],
                    "subtopics": item["subtopics"],
                }
                for item in outline["topics"]
            ]
            lecture_title = outline.get("lecture_title")
            if not isinstance(lecture_title, str) or not lecture_title.strip():
                first_topic = next(
                    (
                        item["topic"].strip()
                        for item in outline.get("topics", [])
                        if isinstance(item, dict)
                        and isinstance(item.get("topic"), str)
                        and item["topic"].strip()
                    ),
                    None,
                )
                lecture_title = first_topic or Path(original_name).stem.replace(
                    "_", " "
                )
                provenance = outline.get("provenance")
                if isinstance(provenance, list):
                    outline["provenance"] = [
                        item
                        for item in provenance
                        if not (
                            isinstance(item, dict)
                            and item.get("field") == "lecture_title"
                        )
                    ]
            outline["lecture_title"] = lecture_title
            parsed_data = {
                "summary": _lecture_summary(outline),
                "course_description": course_description,
                "lecture_title": lecture_title,
                "learning_outcomes": outline["learning_outcomes"],
                "learning_outcome_origins": outcome_origins,
                "topics": topic_blocks,
                "bloom_level": outline.get("bloom_level", {}).get("level"),
                "bloom_alignment": alignment,
                "lecture_outline": outline,
            }
            lecture_no = outline.get("lecture_no")
            numeric_lecture_no = (
                lecture_no
                if isinstance(lecture_no, int) and not isinstance(lecture_no, bool)
                else None
            )
            if numeric_lecture_no is None and isinstance(lecture_no, str):
                match = re.search(r"\d+", lecture_no)
                numeric_lecture_no = int(match.group()) if match else None
            siblings = [
                item
                for item in store.list_nodes("LECTURE")
                if item.get("parent_id") == course_id and course_id
            ]
            used_sequences = {
                item.get("metadata", {}).get("sequence_number")
                for item in siblings
            }
            sequence_number = (
                numeric_lecture_no
                if numeric_lecture_no and numeric_lecture_no not in used_sequences
                else (next_course_sequence(course_id) if course_id else len(siblings) + 1)
            )
            subtitle = (
                f"{course.get('code', '')} | {course.get('name', '')} | "
                f"Lecture {lecture_no if lecture_no is not None else sequence_number}"
                if course
                else (
                    f"{outline.get('course_code') or 'Course code not stated'} | "
                    f"{outline.get('course_title') or 'Course title not stated'} | "
                    f"Lecture {lecture_no if lecture_no is not None else sequence_number}"
                )
            )
            sections = [
                ("Course Description", [course_description]),
                ("Lecture Summary", [parsed_data["summary"]]),
                (
                    "Learning Outcomes",
                    [
                        f"{origin}: {outcome}"
                        for outcome, origin in zip(
                            parsed_data["learning_outcomes"],
                            parsed_data["learning_outcome_origins"],
                        )
                    ],
                ),
                (
                    "Topics and Subtopics",
                    [
                        f"{topic['topic_name']}: "
                        + (
                            "; ".join(topic["subtopics"])
                            if topic["subtopics"]
                            else "No subtopics recorded"
                        )
                        for topic in topic_blocks
                    ],
                ),
                (
                    "Bloom Level and Alignment",
                    [
                        f"{parsed_data['bloom_level'] or 'Not determined'} — "
                        f"{alignment['alignment_percent'] if alignment['alignment_percent'] is not None else 'not assessed'}% — "
                        f"{bloom_level.get('bloom_description') if isinstance(bloom_level, dict) else ''} "
                        f"{alignment['alignment_notes']}"
                    ],
                ),
                (
                    "Topic and Subtopic Bloom Assessment",
                    [
                        f"{item['kind'].title()}: {item['description']} — "
                        f"{item['inferred_level'] or 'Not assessed'} "
                        f"({item['alignment'].replace('_', ' ')})"
                        for item in alignment["items"]
                    ],
                ),
            ]
            render_pdf(pdf_path, lecture_title, subtitle, sections)
            json_path.write_text(
                json.dumps(outline, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            lecture = _node(
                "LECTURE",
                f"Lecture {lecture_no if lecture_no is not None else sequence_number}: {lecture_title}",
                None,
                course_id,
                draft["created_by"],
                [],
                {
                    "original_file_url": f"uploads/{upload_path.name}",
                    "sequence_number": sequence_number,
                    "source_lecture_no": lecture_no,
                    "source_filename": original_name,
                    "course_description": course_description,
                    "outcome_mode": outcome_mode,
                },
                parsed_data,
            )
            lecture["_id"] = lecture_id
            lecture["generated_pdf_url"] = f"reports/{pdf_path.name}"
            store.add_node(lecture)
        except (FileNotFoundError, OSError, RuntimeError, ValueError) as exc:
            if json_path is not None:
                json_path.unlink(missing_ok=True)
            if pdf_path is not None:
                pdf_path.unlink(missing_ok=True)
            flash(str(exc), "error")
            return render_template(
                "lecture_outcomes.html",
                draft_id=draft_id,
                draft=draft,
                outline=draft["outline"],
                batch_index=batch_index,
                batch_count=batch_count,
                outcome_origins=_learning_outcome_origins(draft["outline"]),
                error=str(exc),
            )

        try:
            store.delete_draft(draft_id)
        except RuntimeError as exc:
            flash(f"Lecture saved, but its temporary draft could not be removed: {exc}", "error")
        batch_id = draft.get("batch_id")
        if isinstance(batch_id, str):
            pending_batch = [
                (pending_id, pending)
                for pending_id, pending in store.list_drafts()
                if pending.get("batch_id") == batch_id
                and pending_id != draft_id
                and pending.get("created_by")
                == session.get("user_id", "demo-lecturer")
            ]
            if pending_batch:
                pending_batch.sort(
                    key=lambda item: item[1].get("batch_index", 0)
                )
                next_draft_id = pending_batch[0][0]
                flash(
                    f"Lecture {batch_index} of {batch_count} saved. "
                    f"Continue reviewing {pending_batch[0][1]['source_filename']}.",
                    "success",
                )
                return redirect(
                    url_for("lecture_outcomes", draft_id=next_draft_id)
                )
        flash("Lecture summary and PDF generated.", "success")
        return redirect(url_for("lecture_detail", lecture_id=lecture_id))

    @app.post("/lectures/drafts/<draft_id>/cancel")
    def cancel_lecture_draft(draft_id: str) -> Any:
        draft = lecture_draft(draft_id)
        batch_id = draft.get("batch_id")
        drafts_to_delete = (
            [
                (candidate_id, candidate)
                for candidate_id, candidate in store.list_drafts()
                if candidate.get("batch_id") == batch_id
                and candidate.get("created_by")
                == session.get("user_id", "demo-lecturer")
            ]
            if isinstance(batch_id, str)
            else [(draft_id, draft)]
        )
        try:
            for candidate_id, candidate in drafts_to_delete:
                upload_name = candidate.get("upload_filename")
                if isinstance(upload_name, str):
                    safe_name = Path(upload_name.replace("\\", "/")).name
                    if safe_name:
                        (store.uploads_dir / safe_name).unlink(missing_ok=True)
                store.delete_draft(candidate_id)
        except (OSError, RuntimeError) as exc:
            flash(str(exc), "error")
            return redirect(url_for("lecture_outcomes", draft_id=draft_id))
        flash(
            f"Discarded {len(drafts_to_delete)} lecture draft(s).",
            "success",
        )
        return redirect(url_for("dashboard"))

    @app.get("/lectures/<lecture_id>")
    def lecture_detail(lecture_id: str) -> str:
        lecture = find_node(lecture_id, "LECTURE")
        if not can_view_lecture(lecture):
            abort(403)
        course = store.get_node(lecture.get("parent_id", "")) if lecture.get("parent_id") else None
        courses = [
            item for item in store.list_nodes("COURSE") if accessible_course(item)
        ]
        parsed_data = lecture.get("parsed_data", {})
        report_data = dict(parsed_data)
        outline = copy.deepcopy(parsed_data.get("lecture_outline", {}))
        if not isinstance(outline, dict):
            outline = {}
        outline_bloom = outline.get("bloom_level")
        if not isinstance(outline_bloom, dict):
            outline_bloom = {}
            outline["bloom_level"] = outline_bloom
        raw_bloom_level = parsed_data.get("bloom_level")
        if raw_bloom_level is None:
            raw_bloom_level = outline_bloom.get("level")
        bloom_level = canonical_bloom_level(raw_bloom_level)
        outline_bloom["level"] = bloom_level
        outline_bloom["bloom_description"] = bloom_level_description(bloom_level)
        report_data["bloom_level"] = bloom_level
        report_data["lecture_outline"] = outline
        topics_for_alignment = [
            {
                "topic": item["topic_name"],
                "subtopics": item.get("subtopics", []),
            }
            for item in parsed_data.get("topics", [])
            if isinstance(item, dict)
            and isinstance(item.get("topic_name"), str)
            and isinstance(item.get("subtopics", []), list)
        ]
        report_data["bloom_alignment"] = _alignment(
            topics_for_alignment,
            bloom_level,
        )
        outcome_origins = parsed_data.get("learning_outcome_origins")
        if not isinstance(outcome_origins, list) or len(outcome_origins) != len(
            parsed_data.get("learning_outcomes", [])
        ):
            outcome_origins = _learning_outcome_origins(
                outline
            )
        return render_template(
            "lecture.html",
            lecture=lecture,
            course=course,
            courses=courses,
            report_data=report_data,
            outcome_origins=outcome_origins,
        )

    @app.post("/lectures/<lecture_id>/delete")
    def delete_lecture(lecture_id: str) -> Any:
        lecture = find_node(lecture_id, "LECTURE")
        if not is_admin() and lecture.get("created_by") != session.get(
            "user_id", "demo-lecturer"
        ):
            abort(403)
        parent_id = lecture.get("parent_id")
        try:
            _, cleanup_errors = delete_records({lecture_id})
        except (OSError, RuntimeError, ValueError) as exc:
            flash(f"Could not delete lecture '{lecture['name']}': {exc}", "error")
            return redirect(url_for("lecture_detail", lecture_id=lecture_id))
        if cleanup_errors:
            flash(
                f"Lecture '{lecture['name']}' was deleted, but some associated "
                "files could not be removed: " + "; ".join(cleanup_errors),
                "error",
            )
        else:
            flash(f"Deleted lecture '{lecture['name']}'.", "success")
        if parent_id and store.get_node(parent_id):
            return redirect(url_for("course_detail", course_id=parent_id))
        return redirect(url_for("dashboard"))

    @app.post("/lectures/<lecture_id>/move")
    def move_lecture(lecture_id: str) -> Any:
        lecture = find_node(lecture_id, "LECTURE")
        if is_admin() or lecture.get("created_by") != session.get(
            "user_id", "demo-lecturer"
        ):
            abort(403)
        if lecture.get("parent_id"):
            abort(400, description="Only unassigned personal-library lectures can be moved.")
        destination_id = request.form.get("course_id", "")
        course = find_node(destination_id, "COURSE")
        if not accessible_course(course):
            abort(403)
        metadata = lecture.get("metadata", {})
        current_sequence = metadata.get("sequence_number")
        used_sequences = {
            item.get("metadata", {}).get("sequence_number")
            for item in course_lectures(destination_id)
        }
        if metadata.get("source_lecture_no") is None or current_sequence in used_sequences:
            current_sequence = next_course_sequence(destination_id)
        outline = lecture.get("parsed_data", {}).get("lecture_outline", {})
        lecture_title = (
            outline.get("lecture_title")
            or lecture.get("parsed_data", {}).get("lecture_title")
            or next(
                (
                    topic["topic"]
                    for topic in outline.get("topics", [])
                    if isinstance(topic, dict)
                    and isinstance(topic.get("topic"), str)
                    and topic["topic"].strip()
                ),
                None,
            )
            or re.sub(
                r"^Lecture\s+\d+:\s*",
                "",
                lecture.get("name", "Lecture"),
            )
        )
        store.update_node(
            lecture_id,
            {
                "parent_id": destination_id,
                "name": f"Lecture {current_sequence}: {lecture_title}",
                "metadata": {**metadata, "sequence_number": current_sequence},
            },
        )
        flash(f"Moved lecture into {course['name']}.", "success")
        return redirect(url_for("course_detail", course_id=destination_id))

    def course_lectures(course_id: str) -> list[dict[str, Any]]:
        return [
            lecture
            for lecture in store.list_nodes("LECTURE")
            if lecture.get("parent_id") == course_id
        ]

    def build_course_summary(course: dict[str, Any]) -> dict[str, Any]:
        lectures = course_lectures(course["_id"])
        if not lectures:
            raise ValueError("Upload or move at least one lecture into this course first.")
        normalized_lectures: list[dict[str, Any]] = []
        for default_sequence, lecture in enumerate(lectures, start=1):
            parsed = lecture.get("parsed_data", {})
            outline = parsed.get("lecture_outline", {})
            sequence_value = lecture.get("metadata", {}).get("sequence_number")
            sequence = (
                sequence_value
                if isinstance(sequence_value, int) and not isinstance(sequence_value, bool)
                else default_sequence
            )
            normalized_lectures.append(
                {
                    "lecture_no": sequence,
                    "lecture_title": (
                        parsed.get("lecture_title")
                        or outline.get("lecture_title")
                        or lecture.get("name", "Lecture")
                    ),
                    "source_document": lecture.get("metadata", {}).get(
                        "source_filename", lecture["name"]
                    ),
                    "node_id": lecture["_id"],
                    "learning_outcomes": parsed.get("learning_outcomes", []),
                    "topics": [
                        {
                            "topic": topic.get("topic_name"),
                            "subtopics": topic.get("subtopics", []),
                        }
                        for topic in parsed.get("topics", [])
                        if isinstance(topic, dict)
                    ],
                    "summary": parsed.get("summary", ""),
                    "bloom_level": parsed.get("bloom_level"),
                    "bloom_alignment": parsed.get("bloom_alignment"),
                }
            )
        return _aggregate_course_data(
            {
                "schema_version": 1,
                "course": {
                    "course_code": course.get("code") or "",
                    "course_title": course["name"],
                    "course_description": course.get("metadata", {}).get(
                        "description", ""
                    ),
                },
                "lectures": normalized_lectures,
            }
        )

    @app.post("/courses/<course_id>/aggregate")
    def aggregate_course(course_id: str) -> Any:
        course = find_node(course_id, "COURSE")
        if not accessible_course(course):
            abort(403)
        try:
            summary = build_course_summary(course)
            pdf_path = store.reports_dir / f"{course_id}.pdf"
            json_path = store.reports_dir / f"{course_id}.json"
            lecture_bloom_lines: list[str] = []
            for lecture in course_lectures(course_id):
                parsed = lecture.get("parsed_data", {})
                outline = parsed.get("lecture_outline", {})
                lecture_number = (
                    outline.get("lecture_no")
                    or lecture.get("metadata", {}).get("sequence_number", "—")
                )
                alignment = parsed.get("bloom_alignment", {})
                notes = (
                    alignment.get("alignment_notes", "Review required")
                    if isinstance(alignment, dict)
                    else "Review required"
                )
                bloom_level = canonical_bloom_level(parsed.get("bloom_level"))
                lecture_bloom_lines.append(
                    f"Lecture {lecture_number} — "
                    f"{parsed.get('lecture_title') or outline.get('lecture_title') or lecture.get('name', 'Lecture')}: "
                    f"{bloom_level or 'Not determined'} — {notes}"
                )
            sections = [
                ("Course Description", [summary["course_description"]]),
                ("Course Summary", [summary["summary"]]),
                ("Overall Learning Outcomes", summary["overall_learning_outcomes"]),
                (
                    "Topics and Subtopics",
                    [
                        f"{topic['topic']}: " + (
                            "; ".join(topic["subtopics"])
                            if topic["subtopics"]
                            else "No subtopics recorded"
                        )
                        + f" (Lectures {', '.join(map(str, topic['covered_in_lectures']))})"
                        for topic in summary["course_topics"]
                    ],
                ),
                (
                    "Bloom Level and Alignment",
                    [
                        f"{summary['overall_bloom_alignment']['primary_level']} — "
                        f"{summary['overall_bloom_alignment']['alignment_summary']}"
                    ],
                ),
                (
                    "Lecture Bloom Levels and Alignment",
                    lecture_bloom_lines,
                ),
                (
                    "Lectures Included",
                    [
                        f"Lecture {item['lecture_no']} — {item['lecture_title']}: "
                        f"{item['source_document']}"
                        for item in summary["lectures_included"]
                    ],
                ),
            ]
            render_pdf(
                pdf_path,
                f"{course['code']} — {course['name']}",
                "Course aggregation",
                sections,
            )
            json_path.write_text(
                json.dumps(
                    summary,
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            course_parsed_data = {
                **course.get("parsed_data", {}),
                "summary": summary["summary"],
                "learning_outcomes": summary["overall_learning_outcomes"],
                "topics": summary["course_topics"],
                "overall_bloom_alignment": summary["overall_bloom_alignment"],
            }
            store.update_node(
                course_id,
                {
                    "parsed_data": course_parsed_data,
                    "generated_pdf_url": f"reports/{pdf_path.name}",
                    "metadata": {
                        **course.get("metadata", {}),
                        "summary_json_url": f"reports/{json_path.name}",
                    },
                },
            )
        except (FileNotFoundError, OSError, RuntimeError, ValueError) as exc:
            flash(str(exc), "error")
            return redirect(url_for("course_detail", course_id=course_id))
        flash("Course aggregation regenerated.", "success")
        return redirect(url_for("course_detail", course_id=course_id))

    def build_school_summary(school: dict[str, Any]) -> dict[str, Any]:
        courses = [
            course
            for course in store.list_nodes("COURSE")
            if course.get("parent_id") == school["_id"]
        ]
        if not courses:
            raise ValueError("Add at least one course to this school first.")
        normalized_courses: list[dict[str, Any]] = []
        for course in courses:
            parsed = course.get("parsed_data", {})
            lecture_nodes = course_lectures(course["_id"])
            assigned = course.get("assigned_user_ids", [])
            normalized_course: dict[str, Any] = {
                "course_code": course.get("code") or "",
                "course_title": course["name"],
                "course_description": course.get("metadata", {}).get(
                    "description", ""
                ),
                "assigned_lecturer": (
                    _DEMO_USERS.get(assigned[0], {}).get("name", assigned[0])
                    if assigned
                    else None
                ),
            }
            if lecture_nodes:
                normalized_course["lectures"] = [
                    {
                        "lecture_no": lecture.get("metadata", {}).get(
                            "sequence_number"
                        )
                        or sequence,
                        "lecture_title": (
                            lecture.get("parsed_data", {}).get("lecture_title")
                            or lecture.get("parsed_data", {})
                            .get("lecture_outline", {})
                            .get("lecture_title")
                            or lecture.get("name", "Lecture")
                        ),
                        "source_document": lecture.get("metadata", {}).get(
                            "source_filename", lecture.get("name", "")
                        ),
                        "node_id": lecture.get("_id", ""),
                        "learning_outcomes": lecture.get("parsed_data", {}).get(
                            "learning_outcomes", []
                        ),
                        "topics": [
                            {
                                "topic": topic.get("topic_name"),
                                "subtopics": topic.get("subtopics", []),
                            }
                            for topic in lecture.get("parsed_data", {}).get(
                                "topics", []
                            )
                            if isinstance(topic, dict)
                        ],
                        "summary": lecture.get("parsed_data", {}).get(
                            "summary", ""
                        ),
                        "bloom_level": lecture.get("parsed_data", {}).get(
                            "bloom_level"
                        ),
                        "bloom_alignment": lecture.get("parsed_data", {}).get(
                            "bloom_alignment"
                        ),
                    }
                    for sequence, lecture in enumerate(lecture_nodes, start=1)
                ]
            elif parsed.get("overall_bloom_alignment") is not None:
                normalized_course["course_summary"] = {
                    "overall_learning_outcomes": parsed.get(
                        "learning_outcomes", []
                    ),
                    "overall_bloom_alignment": parsed["overall_bloom_alignment"],
                }
            else:
                normalized_course["learning_outcomes"] = parsed.get(
                    "learning_outcomes", []
                )
                normalized_course["bloom_level"] = parsed.get(
                    "bloom_level", "Not determined"
                )
                normalized_course["is_bloom_aligned"] = False
            normalized_courses.append(normalized_course)
        return _aggregate_school_data(
            {
                "schema_version": 1,
                "school": {
                    "university_name": school.get("metadata", {}).get(
                        "university_name", ""
                    ),
                    "school_name": school["name"],
                    "school_learning_outcomes": school.get("metadata", {}).get(
                        "school_learning_outcomes", []
                    ),
                },
                "courses": normalized_courses,
            }
        )

    @app.post("/schools/<school_id>/aggregate")
    def aggregate_school(school_id: str) -> Any:
        if not is_admin():
            abort(403)
        school = find_node(school_id, "SCHOOL")
        try:
            summary = build_school_summary(school)
            pdf_path = store.reports_dir / f"{school_id}.pdf"
            json_path = store.reports_dir / f"{school_id}.json"
            sections = [
                ("University and School", [summary["university_name"], summary["school_name"]]),
                ("Date Created", [summary["date_created"]]),
                ("School Learning Outcomes", summary["school_learning_outcomes"]),
                (
                    "Courses Overview",
                    [
                        f"{course['course_code']} — {course['course_title']} | "
                        f"Lecturer: {course['assigned_lecturer'] or 'Unassigned'}"
                        for course in summary["courses_overview"]
                    ],
                ),
                (
                    "Bloom Distribution and Course Alignment",
                    [
                        f"{level}: {summary['school_bloom_distribution'][level]}"
                        for level in _BLOOM_ORDER
                    ]
                    + [
                        f"{course['course_code']} — {course['course_title']}: "
                        f"{course['bloom_level']} — "
                        f"{'Aligned' if course['is_bloom_aligned'] else 'Not aligned / review'}"
                        for course in summary["courses_overview"]
                    ],
                ),
            ]
            render_pdf(pdf_path, school["name"], summary["university_name"], sections)
            json_path.write_text(
                json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            store.update_node(
                school_id,
                {
                    "parsed_data": {
                        **school.get("parsed_data", {}),
                        "summary": (
                            f"{school['name']} contains {len(summary['courses_overview'])} "
                            "course(s)."
                        ),
                        "learning_outcomes": summary["school_learning_outcomes"],
                        "topics": [],
                        "school_summary": summary,
                    },
                    "generated_pdf_url": f"reports/{pdf_path.name}",
                    "metadata": {
                        **school.get("metadata", {}),
                        "summary_json_url": f"reports/{json_path.name}",
                    },
                },
            )
        except (FileNotFoundError, OSError, RuntimeError, ValueError) as exc:
            flash(str(exc), "error")
            return redirect(url_for("school_detail", school_id=school_id))
        flash("School aggregation regenerated.", "success")
        return redirect(url_for("school_detail", school_id=school_id))

    @app.get("/reports/<node_id>.pdf")
    def download_pdf(node_id: str) -> Any:
        node = store.get_node(node_id)
        if node is None:
            abort(404)
        if node["type"] == "LECTURE" and not can_view_lecture(node):
            abort(403)
        if node["type"] == "COURSE" and not accessible_course(node):
            abort(403)
        if node["type"] == "SCHOOL" and not is_admin():
            abort(403)
        return send_from_directory(
            store.reports_dir,
            f"{node_id}.pdf",
            as_attachment=True,
            download_name=f"{secure_filename(node.get('name', 'report'))}.pdf",
        )

    @app.get("/reports/<node_id>.json")
    def download_json(node_id: str) -> Any:
        node = store.get_node(node_id)
        if node is None:
            abort(404)
        if node["type"] == "LECTURE" and not can_view_lecture(node):
            abort(403)
        if node["type"] == "COURSE" and not accessible_course(node):
            abort(403)
        if node["type"] == "SCHOOL" and not is_admin():
            abort(403)
        return send_from_directory(
            store.reports_dir,
            f"{node_id}.json",
            as_attachment=True,
            download_name=f"{secure_filename(node.get('name', 'report'))}.json",
        )

    return app


app = create_app()


if __name__ == "__main__":
    app.run(
        host=os.environ.get("LECTURE_APP_HOST", "127.0.0.1"),
        port=int(os.environ.get("LECTURE_APP_PORT", "5000")),
        debug=False,
    )
