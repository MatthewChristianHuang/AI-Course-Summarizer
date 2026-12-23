"""Local Flask application for lecture, course, and school summaries."""

from __future__ import annotations

import copy
import json
import os
import re
import secrets
from pathlib import Path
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

from backend_tools.aggregation import (
    aggregate_course as _aggregate_course_data,
)
from backend_tools.aggregation import (
    aggregate_school as _aggregate_school_data,
)
from backend_tools.CourseOutcomeGenerator import (
    generate_course_learning_outcomes,
    generate_programme_learning_outcomes,
    generate_school_learning_outcomes,
)
from backend_tools.LectureJsonGenerator import generate_lecture_json
from backend_tools.normalizer import (
    bloom_level_description,
    bloom_level_distribution,
    canonical_bloom_level,
)
from backend_tools.schema_validation import validate_json_schema
from backend_tools.skillsfuture import job_role_options, recommend_job_roles
from backend_tools.storage import create_store, new_id, utc_now
from backend_tools.web_reports import render_pdf

_DEMO_USERS = {
    "demo-admin": {"name": "Demo Administrator", "role": "admin"},
    "demo-lecturer": {"name": "Demo Lecturer", "role": "lecturer"},
    "demo-lecturer-2": {"name": "Demo Lecturer 2", "role": "lecturer"},
}
UNIVERSITY_NAME = "Singapore Management University"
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


def _split_lines(value: str) -> list[str]:
    return [line.strip() for line in value.splitlines() if line.strip()]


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


def _learning_outcome_assessments(
    outcomes: Any,
    raw_assessments: Any,
) -> list[dict[str, Any]]:
    """Utility: Align stored Bloom assessments with their learning outcomes."""
    if not isinstance(outcomes, list):
        return []
    assessments_by_outcome: dict[str, list[dict[str, Any]]] = {}
    if isinstance(raw_assessments, list):
        for assessment in raw_assessments:
            if not isinstance(assessment, dict):
                continue
            learning_outcome = assessment.get("learning_outcome")
            if isinstance(learning_outcome, str):
                assessments_by_outcome.setdefault(learning_outcome, []).append(
                    assessment
                )
    aligned: list[dict[str, Any]] = []
    for outcome in outcomes:
        if not isinstance(outcome, str):
            continue
        matching_assessments = assessments_by_outcome.get(outcome, [])
        assessment = matching_assessments.pop(0) if matching_assessments else {}
        level = canonical_bloom_level(assessment.get("bloom_level"))
        aligned.append({"learning_outcome": outcome, "bloom_level": level})
    return aligned


def _highest_bloom_level(assessments: list[dict[str, Any]]) -> str | None:
    levels = {
        canonical_bloom_level(assessment.get("bloom_level"))
        for assessment in assessments
        if isinstance(assessment, dict)
    }
    known_levels = [level for level in _BLOOM_ORDER if level in levels]
    return known_levels[-1] if known_levels else None


def _confirmed_learning_outcomes(
    original_outline: dict[str, Any],
    submitted_outcomes: list[str],
) -> tuple[list[str], list[str], list[dict[str, Any]], list[dict[str, Any]]]:
    outcomes = [" ".join(outcome.split()) for outcome in submitted_outcomes]
    if len({outcome.casefold() for outcome in outcomes}) != len(outcomes):
        raise ValueError("Learning outcomes must be distinct.")

    original_outcomes = original_outline.get("learning_outcomes", [])
    original_origins = _learning_outcome_origins(original_outline)
    original_indices = {
        " ".join(outcome.split()): index
        for index, outcome in enumerate(original_outcomes)
        if isinstance(outcome, str)
    }
    provenance = original_outline.get("provenance")
    provenance_by_index: dict[int, dict[str, Any]] = {}
    retained_provenance = []
    for item in provenance if isinstance(provenance, list) else []:
        field = item.get("field") if isinstance(item, dict) else None
        match = (
            re.fullmatch(r"learning_outcomes\[(\d+)\]", field)
            if isinstance(field, str)
            else None
        )
        if match:
            provenance_by_index[int(match.group(1))] = item
        elif isinstance(item, dict):
            retained_provenance.append(item)

    origins: list[str] = []
    for index, outcome in enumerate(outcomes):
        original_index = original_indices.get(outcome)
        if original_index is None:
            origins.append("Generated")
            continue
        origins.append(
            original_origins[original_index]
            if original_index < len(original_origins)
            else "Generated"
        )
        source_provenance = provenance_by_index.get(original_index)
        if source_provenance:
            updated_provenance = dict(source_provenance)
            updated_provenance["field"] = f"learning_outcomes[{index}]"
            retained_provenance.append(updated_provenance)

    assessments = _learning_outcome_assessments(
        outcomes,
        original_outline.get("learning_outcome_assessments"),
    )
    return outcomes, origins, assessments, retained_provenance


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
        "_id": new_id(),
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
    store = create_store(app.config["DATA_DIR"])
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

    def get_programme_courses(
        programme: dict[str, Any],
    ) -> tuple[dict[str, Any], list[str]]:
        metadata = programme.get("metadata")
        if not isinstance(metadata, dict):
            raise ValueError(f"Programme '{programme['name']}' has invalid metadata.")
        course_ids = metadata.get("course_ids", [])
        if not isinstance(course_ids, list) or any(
            not isinstance(course_id, str) for course_id in course_ids
        ):
            raise ValueError(f"Programme '{programme['name']}' has an invalid course list.")
        return metadata, course_ids

    def invalidate_programme_summary(
        programme: dict[str, Any],
        course_ids: list[str] | None = None,
    ) -> list[str]:
        metadata, _ = get_programme_courses(programme)
        parsed_data = programme.get("parsed_data")
        if not isinstance(parsed_data, dict):
            raise RuntimeError(
                f"Programme '{programme.get('name', programme['_id'])}' "
                "has invalid stored metadata."
            )
        updated_metadata = dict(metadata)
        updated_metadata.pop("summary_json_url", None)
        if course_ids is not None:
            updated_metadata["course_ids"] = course_ids
        updated_parsed_data = dict(parsed_data)
        updated_parsed_data.update({"summary": None, "topics": []})
        updated_parsed_data.pop("programme_summary", None)
        store.update_node(
            programme["_id"],
            {
                "metadata": updated_metadata,
                "parsed_data": updated_parsed_data,
                "generated_pdf_url": None,
            },
        )
        cleanup_errors: list[str] = []
        for suffix in (".pdf", ".json"):
            try:
                (store.reports_dir / f"{programme['_id']}{suffix}").unlink(
                    missing_ok=True
                )
            except OSError as exc:
                cleanup_errors.append(f"{programme['_id']}{suffix}: {exc}")
        return cleanup_errors

    def delete_records(node_ids: set[str]) -> tuple[list[str], list[str]]:
        nodes = [
            node for node in store.list_nodes() if node.get("_id") in node_ids
        ]
        drafts = store.list_drafts()
        removed = store.delete_nodes(node_ids)
        removed_ids = {node.get("_id") for node in removed}
        cleanup_errors: list[str] = []
        removed_course_ids = {
            node["_id"] for node in removed if node.get("type") == "COURSE"
        }
        affected_course_ids = removed_course_ids | {
            node["parent_id"]
            for node in removed
            if node.get("type") == "LECTURE"
            and isinstance(node.get("parent_id"), str)
        }
        for programme in store.list_nodes("PROGRAMME"):
            metadata = programme.get("metadata")
            if not isinstance(metadata, dict):
                continue
            course_ids = metadata.get("course_ids")
            if not isinstance(course_ids, list) or not any(
                course_id in affected_course_ids for course_id in course_ids
            ):
                continue
            retained_ids = [
                course_id
                for course_id in course_ids
                if course_id not in removed_course_ids
            ]
            try:
                cleanup_errors.extend(
                    invalidate_programme_summary(
                        programme,
                        retained_ids
                        if len(retained_ids) != len(course_ids)
                        else None,
                    )
                )
            except (KeyError, RuntimeError, ValueError) as exc:
                cleanup_errors.append(
                    f"programme {programme.get('name', programme['_id'])}: {exc}"
                )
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
                    "topics": [],
                }
            )
            if ancestor_type == "SCHOOL":
                parsed_data.pop("school_summary", None)
                parsed_data.pop("learning_outcomes", None)
            else:
                parsed_data["learning_outcomes"] = []
                parsed_data.pop("overall_bloom_level", None)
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
        if draft is None or draft.get("kind") == "aggregation":
            abort(404)
        if draft.get("created_by") != session.get("user_id", "demo-lecturer"):
            abort(403)
        course_id = draft.get("course_id")
        if course_id:
            course = find_node(course_id, "COURSE")
            if not accessible_course(course):
                abort(403)
        return draft

    def job_role_draft(
        draft_id: str,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        if is_admin():
            abort(403)
        try:
            draft = store.get_draft(draft_id)
        except ValueError:
            abort(404)
        if not isinstance(draft, dict) or draft.get("kind") != "job_role_review":
            abort(404)
        course = find_node(draft.get("course_id", ""), "COURSE")
        if not accessible_course(course):
            abort(403)
        if draft.get("created_by") != session.get("user_id", "demo-lecturer"):
            abort(403)
        return draft, course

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
        if not name:
            flash("Enter a school name.", "error")
            return redirect(url_for("dashboard"))
        school = _node(
            "SCHOOL",
            name,
            request.form.get("code", "").strip() or None,
            None,
            session["user_id"],
            [],
            {"university_name": UNIVERSITY_NAME},
            {
                "summary": None,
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
        programmes = [
            programme
            for programme in store.list_nodes("PROGRAMME")
            if programme.get("parent_id") == school_id
        ]
        return render_template(
            "school.html",
            school=school,
            courses=courses,
            programmes=programmes,
        )

    @app.post("/schools/<school_id>/delete")
    def delete_school(school_id: str) -> Any:
        if not is_admin():
            abort(403)
        school = find_node(school_id, "SCHOOL")
        programme_ids = {
            programme["_id"]
            for programme in store.list_nodes("PROGRAMME")
            if programme.get("parent_id") == school_id
        }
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
                {school_id, *programme_ids, *course_ids, *lecture_ids}
            )
        except (OSError, RuntimeError, ValueError) as exc:
            flash(f"Could not delete school '{school['name']}': {exc}", "error")
            return redirect(url_for("school_detail", school_id=school_id))
        if cleanup_errors:
            flash(
                "School and related records were deleted, but some associated "
                "files or metadata could not be cleaned up: "
                + "; ".join(cleanup_errors),
                "error",
            )
        else:
            flash(
                f"Deleted school '{school['name']}' and "
                f"{len(deleted_names) - 1} related record(s).",
                "success",
            )
        return redirect(url_for("dashboard"))

    @app.post("/schools/<school_id>/programmes")
    def create_programme(school_id: str) -> Any:
        if not is_admin():
            abort(403)
        school = find_node(school_id, "SCHOOL")
        name = request.form.get("name", "").strip()
        if not name:
            flash("Enter a programme name.", "error")
            return redirect(url_for("school_detail", school_id=school_id))
        code = request.form.get("code", "").strip() or None
        programme = _node(
            "PROGRAMME",
            name,
            code,
            school["_id"],
            session["user_id"],
            [],
            {"course_ids": []},
            {"summary": None, "topics": []},
        )
        store.add_node(programme)
        flash(f"Created programme: {name}.", "success")
        return redirect(url_for("school_detail", school_id=school_id))

    @app.get("/programmes/<programme_id>")
    def programme_detail(programme_id: str) -> str:
        if not is_admin():
            abort(403)
        programme = find_node(programme_id, "PROGRAMME")
        school_id = programme.get("parent_id")
        if not isinstance(school_id, str):
            abort(404)
        school = find_node(school_id, "SCHOOL")
        _, course_ids = get_programme_courses(programme)

        all_courses = store.list_nodes("COURSE")
        courses_by_id = {course["_id"]: course for course in all_courses}
        programme_courses = [
            courses_by_id[course_id]
            for course_id in course_ids
            if course_id in courses_by_id
        ]
        course_code_query = request.args.get("course_code", "").strip()
        matching_courses = []
        if course_code_query:
            matching_courses = [
                course
                for course in all_courses
                if isinstance(course.get("code"), str)
                and course_code_query.casefold() in course["code"].casefold()
            ]
            matching_courses.sort(
                key=lambda course: (
                    (course.get("code") or "").casefold(),
                    course.get("name", "").casefold(),
                )
            )
        related_courses = {
            course["_id"]: course
            for course in [*programme_courses, *matching_courses]
        }
        school_names: dict[str, str] = {}
        for course_id, course in related_courses.items():
            source_school = store.get_node(course.get("parent_id", ""))
            school_names[course_id] = (
                source_school.get("name", "Unknown school")
                if source_school
                else "No school"
            )
        return render_template(
            "programme.html",
            programme=programme,
            school=school,
            programme_courses=programme_courses,
            matching_courses=matching_courses,
            course_ids=set(course_ids),
            course_code_query=course_code_query,
            course_school_names=school_names,
        )

    @app.post("/programmes/<programme_id>/courses")
    def add_course_to_programme(programme_id: str) -> Any:
        if not is_admin():
            abort(403)
        programme = find_node(programme_id, "PROGRAMME")
        course = find_node(request.form.get("course_id", ""), "COURSE")
        _metadata, course_ids = get_programme_courses(programme)
        if course["_id"] in course_ids:
            flash(f"{course['code']} is already in this programme.", "error")
        else:
            try:
                cleanup_errors = invalidate_programme_summary(
                    programme,
                    [*course_ids, course["_id"]],
                )
            except (KeyError, RuntimeError, ValueError) as exc:
                flash(
                    f"Could not add {course['code']} to {programme['name']}: {exc}",
                    "error",
                )
            else:
                flash(
                    f"Added {course['code']} {course['name']} to {programme['name']}.",
                    "success",
                )
                if cleanup_errors:
                    flash(
                        "The programme report was invalidated, but generated files "
                        "could not be removed: " + "; ".join(cleanup_errors),
                        "error",
                    )
        return redirect(
            url_for(
                "programme_detail",
                programme_id=programme_id,
                course_code=request.form.get("course_code", ""),
            )
        )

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

    @app.post("/courses/<course_id>/potential-jobs/suggest")
    def suggest_course_job_roles(course_id: str) -> Any:
        if is_admin():
            abort(403)
        course = find_node(course_id, "COURSE")
        if not accessible_course(course):
            abort(403)
        if request.form.get("use_ai_skillsfuture") != "on":
            flash(
                "Confirm that course outcomes and shortlisted SkillsFuture items "
                "may be sent to the configured AI provider.",
                "error",
            )
            return redirect(url_for("course_detail", course_id=course_id))
        outcomes = course.get("parsed_data", {}).get("learning_outcomes", [])
        try:
            recommendations = recommend_job_roles(outcomes, store.data_dir)
            available_roles = job_role_options(store.data_dir)
            existing_roles = course.get("parsed_data", {}).get(
                "potential_job_roles", []
            )
            candidates_by_id = {
                role["role_id"]: role
                for role in (
                    existing_roles if isinstance(existing_roles, list) else []
                )
                if isinstance(role, dict) and isinstance(role.get("role_id"), str)
            }
            candidates_by_id.update(
                {
                    role["role_id"]: role
                    for role in recommendations
                    if isinstance(role.get("role_id"), str)
                }
            )
            draft_id = new_id()
            store.add_draft(
                draft_id,
                {
                    "kind": "job_role_review",
                    "created_by": session.get("user_id", "demo-lecturer"),
                    "course_id": course_id,
                    "suggestions": list(candidates_by_id.values()),
                    "available_roles": available_roles,
                    "created_at": utc_now(),
                },
            )
        except (FileNotFoundError, OSError, RuntimeError, ValueError) as exc:
            flash(str(exc), "error")
            return redirect(url_for("course_detail", course_id=course_id))
        return redirect(
            url_for("confirm_course_job_roles", draft_id=draft_id)
        )

    @app.route("/courses/job-role-drafts/<draft_id>", methods=["GET", "POST"])
    def confirm_course_job_roles(draft_id: str) -> Any:
        draft, course = job_role_draft(draft_id)
        suggestions = draft.get("suggestions", [])
        if not isinstance(suggestions, list) or any(
            not isinstance(role, dict)
            or not isinstance(role.get("role_id"), str)
            or not isinstance(role.get("job_role"), str)
            for role in suggestions
        ):
            raise RuntimeError("The job-role review draft is invalid.")
        available_roles = draft.get("available_roles", [])
        if not isinstance(available_roles, list) or any(
            not isinstance(role, dict)
            or not isinstance(role.get("role_id"), str)
            or not isinstance(role.get("job_role"), str)
            or not isinstance(role.get("sector"), str)
            or not isinstance(role.get("track"), str)
            for role in available_roles
        ):
            raise RuntimeError("The SkillsFuture job-role catalogue is invalid.")
        available_roles_by_id = {
            role["role_id"]: role for role in available_roles
        }

        if request.method == "GET":
            return render_template(
                "course_job_roles_review.html",
                course=course,
                draft_id=draft_id,
                suggestions=suggestions,
                selected_role_ids={
                    role["role_id"] for role in suggestions
                },
                available_roles=available_roles,
                selected_catalog_role_ids=set(),
                error=None,
            )

        if request.form.get("action") == "discard":
            store.delete_draft(draft_id)
            flash("Job-role review discarded.", "success")
            return redirect(
                url_for("course_detail", course_id=course["_id"])
            )

        selected_ids = list(dict.fromkeys(request.form.getlist("selected_job_roles")))
        selected_catalog_ids = list(
            dict.fromkeys(request.form.getlist("additional_job_role_ids"))
        )
        suggestions_by_id = {
            role["role_id"]: role for role in suggestions
        }
        unknown_ids = set(selected_ids) - suggestions_by_id.keys()
        unknown_catalog_ids = set(selected_catalog_ids) - available_roles_by_id.keys()
        error = None
        if unknown_ids:
            error = "The selected job roles were invalid. Refresh and try again."
        elif unknown_catalog_ids:
            error = "Select additional roles from the SkillsFuture list."
        elif len(selected_catalog_ids) > 25:
            error = "Add at most 25 extra job roles at a time."
        elif len(set(selected_ids) | set(selected_catalog_ids)) > 50:
            error = "A course can have at most 50 potential job roles."

        if error is None:
            confirmed_roles: dict[str, dict[str, Any]] = {
                role_id: suggestions_by_id[role_id]
                for role_id in selected_ids
            }
            for role_id in selected_catalog_ids:
                option = available_roles_by_id[role_id]
                confirmed_roles.setdefault(
                    role_id,
                    {
                        **option,
                        "source": "skillsfuture",
                        "match_score": None,
                        "matched_outcomes": [],
                        "matched_items": [],
                    },
                )

            parsed_data = dict(course.get("parsed_data", {}))
            parsed_data["potential_job_roles"] = list(confirmed_roles.values())
            try:
                store.update_node(course["_id"], {"parsed_data": parsed_data})
                store.delete_draft(draft_id)
            except (KeyError, RuntimeError, ValueError) as exc:
                error = str(exc)
            else:
                flash(
                    f"Saved {len(confirmed_roles)} potential job role(s) for "
                    f"{course['code']}.",
                    "success",
                )
                return redirect(
                    url_for("course_detail", course_id=course["_id"])
                )

        return render_template(
            "course_job_roles_review.html",
            course=course,
            draft_id=draft_id,
            suggestions=suggestions,
            selected_role_ids=set(selected_ids),
            available_roles=available_roles,
            selected_catalog_role_ids=set(selected_catalog_ids),
            error=error,
        )

    @app.get("/jobs/<role_id>")
    def job_role_detail(role_id: str) -> Any:
        associated_courses: list[dict[str, Any]] = []
        job_role: dict[str, Any] | None = None
        for course in store.list_nodes("COURSE"):
            if not accessible_course(course):
                continue
            roles = course.get("parsed_data", {}).get("potential_job_roles", [])
            if not isinstance(roles, list):
                continue
            role = next(
                (
                    item
                    for item in roles
                    if isinstance(item, dict) and item.get("role_id") == role_id
                ),
                None,
            )
            if role is None:
                continue
            job_role = role
            associated_courses.append(course)
        if job_role is None:
            abort(404)
        return render_template(
            "job_role.html",
            job_role=job_role,
            courses=associated_courses,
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
                "some associated files or metadata could not be cleaned up: "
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
        upload_errors: list[str] = []
        for uploaded_file in uploaded_files:
            original_name = secure_filename(uploaded_file.filename or "")
            suffix = Path(original_name).suffix.lower()
            if not original_name or suffix not in _ALLOWED_EXTENSIONS:
                upload_errors.append(
                    f"Skipped '{uploaded_file.filename or 'unnamed file'}': "
                    "unsupported file type. Upload a PDF, DOCX, PPTX, TXT, "
                    "or supported image."
                )
                continue
            named_files.append((uploaded_file, original_name, suffix))
        if not named_files:
            for message in upload_errors:
                flash(message, "error")
            return redirect(url_for("dashboard"))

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
        batch_id = new_id() if len(named_files) > 1 else None
        created_drafts: list[str] = []
        for index, (uploaded_file, original_name, suffix) in enumerate(
            named_files, start=1
        ):
            draft_id = new_id()
            upload_path = store.uploads_dir / f"{draft_id}{suffix}"
            try:
                uploaded_file.save(upload_path)
                outline = generate_lecture_json(
                    upload_path,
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
                try:
                    upload_path.unlink(missing_ok=True)
                except OSError as cleanup_exc:
                    cleanup_errors.append(str(cleanup_exc))
                try:
                    store.delete_draft(draft_id)
                except RuntimeError as cleanup_exc:
                    cleanup_errors.append(str(cleanup_exc))
                message = f"'{original_name}': {exc}"
                if cleanup_errors:
                    message += " Cleanup also failed: " + "; ".join(cleanup_errors)
                upload_errors.append(message)
                continue
            created_drafts.append(draft_id)

        for message in upload_errors:
            flash(message, "error")
        if not created_drafts:
            flash(
                f"No lecture summaries were generated from "
                f"{len(uploaded_files)} uploaded file(s).",
                "error",
            )
            return redirect(url_for("dashboard"))
        if upload_errors:
            flash(
                f"Generated {len(created_drafts)} of {len(uploaded_files)} "
                "uploaded lecture summaries.",
                "success",
            )
        elif len(created_drafts) > 1:
            flash(
                f"Generated {len(created_drafts)} lecture summaries. Review each "
                "summary to finish the batch.",
                "success",
            )
        first_draft_id = created_drafts[0]
        return redirect(url_for("lecture_outcomes", draft_id=first_draft_id))

    @app.route("/lectures/drafts/<draft_id>/outcomes", methods=["GET", "POST"])
    def lecture_outcomes(draft_id: str) -> Any:
        draft = lecture_draft(draft_id)
        outline = copy.deepcopy(draft["outline"])
        outline["learning_outcome_assessments"] = _learning_outcome_assessments(
            outline.get("learning_outcomes", []),
            outline.get("learning_outcome_assessments"),
        )
        batch_index = draft.get("batch_index")
        batch_count = draft.get("batch_count")
        batch_id = draft.get("batch_id")
        has_pending_batch = (
            isinstance(batch_id, str)
            and any(
                pending_id != draft_id
                and pending.get("batch_id") == batch_id
                and pending.get("created_by")
                == session.get("user_id", "demo-lecturer")
                for pending_id, pending in store.list_drafts()
            )
        )
        if request.method == "GET":
            return render_template(
                "lecture_outcomes.html",
                draft_id=draft_id,
                draft=draft,
                outline=outline,
                batch_index=batch_index,
                batch_count=batch_count,
                has_pending_batch=has_pending_batch,
                outcome_origins=_learning_outcome_origins(outline),
                error=None,
            )

        submitted_outcomes = request.form.getlist("learning_outcomes")
        if any(not outcome.strip() for outcome in submitted_outcomes):
            flash("Each learning outcome must contain text or be removed.", "error")
            return render_template(
                "lecture_outcomes.html",
                draft_id=draft_id,
                draft=draft,
                outline=outline,
                batch_index=batch_index,
                batch_count=batch_count,
                has_pending_batch=has_pending_batch,
                outcome_origins=_learning_outcome_origins(outline),
                error="Each learning outcome must contain text or be removed.",
            )
        try:
            (
                confirmed_outcomes,
                outcome_origins,
                outcome_assessments,
                confirmed_provenance,
            ) = _confirmed_learning_outcomes(outline, submitted_outcomes)
        except ValueError as exc:
            return render_template(
                "lecture_outcomes.html",
                draft_id=draft_id,
                draft=draft,
                outline=outline,
                batch_index=batch_index,
                batch_count=batch_count,
                has_pending_batch=has_pending_batch,
                outcome_origins=_learning_outcome_origins(outline),
                error=str(exc),
            )
        outline["learning_outcomes"] = confirmed_outcomes
        outline["learning_outcome_assessments"] = outcome_assessments
        if isinstance(outline.get("provenance"), list):
            outline["provenance"] = confirmed_provenance

        json_path: Path | None = None
        pdf_path: Path | None = None
        try:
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
            bloom_level["level"] = _highest_bloom_level(outcome_assessments)
            bloom_level["bloom_description"] = bloom_level_description(
                bloom_level.get("level")
            )
            outcome_assessments = _learning_outcome_assessments(
                outline["learning_outcomes"],
                outline.get("learning_outcome_assessments"),
            )
            outline["learning_outcome_assessments"] = outcome_assessments
            distribution = bloom_level_distribution(outcome_assessments)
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
                "learning_outcome_assessments": outcome_assessments,
                "learning_outcome_origins": outcome_origins,
                "topics": topic_blocks,
                "bloom_level": outline.get("bloom_level", {}).get("level"),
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
                    "Learning Outcomes and Bloom Levels",
                    [
                        f"{origin}: {assessment['learning_outcome']} — "
                        f"Bloom level: {assessment['bloom_level'] or 'Not determined'}"
                        for assessment, origin in zip(
                            outcome_assessments,
                            parsed_data["learning_outcome_origins"],
                        )
                    ],
                ),
                (
                    "Bloom Level Distribution by Learning Outcome",
                    [
                        f"{item['level']}: {item['count']} "
                        f"({item['percentage']}%)"
                        for item in distribution["items"]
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
                    "Bloom Level",
                    [
                        f"{parsed_data['bloom_level'] or 'Not determined'} — "
                        f"{bloom_level.get('bloom_description') if isinstance(bloom_level, dict) else ''}"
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
                outline=outline,
                batch_index=batch_index,
                batch_count=batch_count,
                has_pending_batch=has_pending_batch,
                outcome_origins=outcome_origins,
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
        report_data.pop("bloom_alignment", None)
        outcomes = report_data.get(
            "learning_outcomes",
            outline.get("learning_outcomes", []),
        )
        raw_assessments = parsed_data.get("learning_outcome_assessments")
        if raw_assessments is None:
            raw_assessments = outline.get("learning_outcome_assessments")
        outcome_assessments = _learning_outcome_assessments(
            outcomes,
            raw_assessments,
        )
        report_data["learning_outcome_assessments"] = outcome_assessments
        distribution = bloom_level_distribution(outcome_assessments)
        outcome_origins = parsed_data.get("learning_outcome_origins")
        if not isinstance(outcome_origins, list) or len(outcome_origins) != len(
            outcomes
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
            bloom_level_distribution=distribution,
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
                "files or metadata could not be cleaned up: "
                + "; ".join(cleanup_errors),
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

    def normalize_hierarchy_courses(
        courses: list[dict[str, Any]],
        include_learning_outcomes: bool,
    ) -> list[dict[str, Any]]:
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
            if include_learning_outcomes:
                course_outcomes = parsed.get("learning_outcomes", [])
                if not isinstance(course_outcomes, list) or any(
                    not isinstance(outcome, str) or not outcome.strip()
                    for outcome in course_outcomes
                ):
                    raise ValueError(
                        f"Course '{course.get('code') or course['name']}' has "
                        "invalid learning outcomes."
                    )
                course_outcomes = list(course_outcomes)
                if not course_outcomes and lecture_nodes:
                    for lecture in lecture_nodes:
                        lecture_outcomes = lecture.get("parsed_data", {}).get(
                            "learning_outcomes", []
                        )
                        if not isinstance(lecture_outcomes, list) or any(
                            not isinstance(outcome, str) or not outcome.strip()
                            for outcome in lecture_outcomes
                        ):
                            raise ValueError(
                                f"Lecture '{lecture.get('name', 'Lecture')}' has "
                                "invalid learning outcomes."
                            )
                        course_outcomes.extend(lecture_outcomes)
                normalized_course["learning_outcomes"] = course_outcomes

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
                        "bloom_level": lecture.get("parsed_data", {}).get(
                            "bloom_level"
                        ),
                    }
                    for sequence, lecture in enumerate(lecture_nodes, start=1)
                ]
            else:
                normalized_course["bloom_level"] = parsed.get(
                    "bloom_level",
                    parsed.get("overall_bloom_level", "Not determined"),
                )
            normalized_courses.append(normalized_course)
        return normalized_courses

    def hierarchy_report_sections(
        summary: dict[str, Any],
        distribution_key: str,
        hierarchy_label: str,
    ) -> list[tuple[str, list[str]]]:
        hierarchy_names = [
            summary["university_name"],
            summary["school_name"],
        ]
        if "programme_name" in summary:
            hierarchy_names.append(summary["programme_name"])

        distribution = summary[distribution_key]
        sections = [
            (
                "University, School, and Programme"
                if "programme_name" in summary
                else "University and School",
                hierarchy_names,
            ),
            ("Date Created", [summary["date_created"]]),
        ]
        if "overall_learning_outcomes" in summary:
            sections.append(
                (
                    f"Overall {hierarchy_label} Learning Outcomes",
                    summary["overall_learning_outcomes"],
                )
            )
        sections.extend(
            [
                (
                    "Courses Overview",
                    [
                        f"{course['course_code']} — {course['course_title']} | "
                        f"Lecturer: {course['assigned_lecturer'] or 'Unassigned'}"
                        for course in summary["courses_overview"]
                    ],
                ),
                (
                    "Bloom Distribution by Course",
                    [
                        f"{level}: {distribution['counts'][level]} "
                        f"course(s) ({distribution['percentages'][level]}%)"
                        for level in _BLOOM_ORDER
                    ]
                    + [
                        (
                            f"Unclassified courses: {distribution['unclassified']} "
                            f"of {distribution['total_courses']}"
                        )
                    ]
                    + [
                        f"{course['course_code']} — {course['course_title']}: "
                        f"{course['bloom_level']}"
                        for course in summary["courses_overview"]
                    ],
                ),
            ]
        )
        return sections

    def create_aggregation_draft(
        node: dict[str, Any],
        report: dict[str, Any],
        use_llm_outcomes: bool,
    ) -> str:
        draft_id = secrets.token_hex(16)
        store.add_draft(
            draft_id,
            {
                "kind": "aggregation",
                "created_by": session.get("user_id", "demo-lecturer"),
                "node_id": node["_id"],
                "node_type": node["type"],
                "report": report,
                "use_llm_outcomes": use_llm_outcomes,
            },
        )
        return draft_id

    def get_aggregation_draft(draft_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
        draft = store.get_draft(draft_id)
        if not isinstance(draft, dict) or draft.get("kind") != "aggregation":
            abort(404)
        node = find_node(draft.get("node_id", ""), draft.get("node_type"))
        if node["type"] == "COURSE":
            if not accessible_course(node):
                abort(403)
            if (
                not is_admin()
                and draft.get("created_by")
                != session.get("user_id", "demo-lecturer")
            ):
                abort(403)
        elif not is_admin():
            abort(403)
        return draft, node

    def finalize_course_report(
        course: dict[str, Any],
        course_report: dict[str, Any],
    ) -> list[str]:
        course_id = course["_id"]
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
            bloom_level = canonical_bloom_level(parsed.get("bloom_level"))
            lecture_bloom_lines.append(
                f"Lecture {lecture_number} — "
                f"{parsed.get('lecture_title') or outline.get('lecture_title') or lecture.get('name', 'Lecture')}: "
                f"{bloom_level or 'Not determined'}"
            )
        sections = [
            ("Course Description", [course_report["course_description"]]),
            (
                "Overall Learning Outcomes",
                course_report["overall_learning_outcomes"],
            ),
            (
                "Topics and Subtopics",
                [
                    f"{topic['topic']}: "
                    + (
                        "; ".join(topic["subtopics"])
                        if topic["subtopics"]
                        else "No subtopics recorded"
                    )
                    + f" (Lectures {', '.join(map(str, topic['covered_in_lectures']))})"
                    for topic in course_report["course_topics"]
                ],
            ),
            (
                "Bloom Distribution by Lecture",
                [
                    f"{level}: {course_report['course_bloom_distribution']['counts'][level]} "
                    f"lecture(s) ({course_report['course_bloom_distribution']['percentages'][level]}%)"
                    for level in _BLOOM_ORDER
                ]
                + [
                    f"Unclassified: {course_report['course_bloom_distribution']['unclassified']} "
                    f"of {course_report['course_bloom_distribution']['total_lectures']} lecture(s)"
                ],
            ),
            ("Overall Bloom Level", [course_report["overall_bloom_level"]]),
            ("Lecture Bloom Levels", lecture_bloom_lines),
            (
                "Lectures Included",
                [
                    f"Lecture {item['lecture_no']} — {item['lecture_title']}: "
                    f"{item['source_document']}"
                    for item in course_report["lectures_included"]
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
            json.dumps(course_report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        course_parsed_data = {
            **course.get("parsed_data", {}),
            "learning_outcomes": course_report["overall_learning_outcomes"],
            "topics": course_report["course_topics"],
            "course_bloom_distribution": course_report["course_bloom_distribution"],
            "overall_bloom_level": course_report["overall_bloom_level"],
        }
        course_parsed_data.pop("summary", None)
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
        cleanup_errors: list[str] = []
        for programme in store.list_nodes("PROGRAMME"):
            metadata = programme.get("metadata")
            course_ids = metadata.get("course_ids") if isinstance(metadata, dict) else None
            if not isinstance(course_ids, list) or course_id not in course_ids:
                continue
            try:
                cleanup_errors.extend(invalidate_programme_summary(programme))
            except (KeyError, RuntimeError, ValueError) as exc:
                cleanup_errors.append(f"{programme.get('name', programme['_id'])}: {exc}")
        return cleanup_errors

    def finalize_school_report(
        school: dict[str, Any],
        summary: dict[str, Any],
    ) -> None:
        school_id = school["_id"]
        pdf_path = store.reports_dir / f"{school_id}.pdf"
        json_path = store.reports_dir / f"{school_id}.json"
        sections = hierarchy_report_sections(
            summary,
            "school_bloom_distribution",
            "School",
        )
        render_pdf(pdf_path, school["name"], summary["university_name"], sections)
        json_path.write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        school_parsed_data = dict(school.get("parsed_data", {}))
        school_parsed_data.pop("learning_outcomes", None)
        school_parsed_data.pop("school_learning_outcomes", None)
        school_parsed_data.update(
            {
                "summary": (
                    f"{school['name']} contains {len(summary['courses_overview'])} "
                    "course(s)."
                ),
                "topics": [],
                "school_summary": summary,
            }
        )
        school_metadata = dict(school.get("metadata", {}))
        school_metadata.pop("school_learning_outcomes", None)
        store.update_node(
            school_id,
            {
                "parsed_data": school_parsed_data,
                "generated_pdf_url": f"reports/{pdf_path.name}",
                "metadata": {
                    **school_metadata,
                    "summary_json_url": f"reports/{json_path.name}",
                },
            },
        )

    def finalize_programme_report(
        programme: dict[str, Any],
        summary: dict[str, Any],
    ) -> None:
        programme_id = programme["_id"]
        pdf_path = store.reports_dir / f"{programme_id}.pdf"
        json_path = store.reports_dir / f"{programme_id}.json"
        sections = hierarchy_report_sections(
            summary,
            "programme_bloom_distribution",
            "Programme",
        )
        render_pdf(
            pdf_path,
            programme["name"],
            summary["university_name"],
            sections,
        )
        json_path.write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        programme_parsed_data = dict(programme.get("parsed_data", {}))
        programme_parsed_data.update(
            {
                "summary": (
                    f"{programme['name']} contains "
                    f"{len(summary['courses_overview'])} course(s)."
                ),
                "topics": [],
                "programme_summary": summary,
            }
        )
        programme_metadata = dict(programme.get("metadata", {}))
        programme_metadata["summary_json_url"] = f"reports/{json_path.name}"
        store.update_node(
            programme_id,
            {
                "parsed_data": programme_parsed_data,
                "generated_pdf_url": f"reports/{pdf_path.name}",
                "metadata": programme_metadata,
            },
        )

    @app.route("/reports/drafts/<draft_id>/outcomes", methods=["GET", "POST"])
    def confirm_aggregation_outcomes(draft_id: str) -> Any:
        draft, node = get_aggregation_draft(draft_id)
        report = copy.deepcopy(draft.get("report", {}))
        if request.method == "GET":
            return render_template(
                "aggregation_outcomes.html",
                draft_id=draft_id,
                node=node,
                outcomes=report.get("overall_learning_outcomes", []),
                error=None,
            )

        if request.form.get("action") == "discard":
            store.delete_draft(draft_id)
            flash("Aggregation draft discarded.", "success")
            endpoint = {
                "COURSE": "course_detail",
                "SCHOOL": "school_detail",
                "PROGRAMME": "programme_detail",
            }[node["type"]]
            return redirect(url_for(endpoint, **{f"{node['type'].lower()}_id": node["_id"]}))

        submitted_outcomes = request.form.getlist("learning_outcomes")
        if any(not outcome.strip() for outcome in submitted_outcomes):
            error = "Each learning outcome must contain text or be removed."
        elif len({outcome.strip().casefold() for outcome in submitted_outcomes}) != len(
            submitted_outcomes
        ):
            error = "Learning outcomes must be distinct."
        else:
            outcomes = [" ".join(outcome.split()) for outcome in submitted_outcomes]
            if node["type"] == "COURSE" or outcomes:
                report["overall_learning_outcomes"] = outcomes
            else:
                report.pop("overall_learning_outcomes", None)
            draft["report"] = report
            try:
                store.add_draft(draft_id, draft)
                schema_by_type = {
                    "COURSE": "course_summary.schema.json",
                    "SCHOOL": "school_summary.schema.json",
                    "PROGRAMME": "programme_summary.schema.json",
                }
                validate_json_schema(
                    report,
                    schema_by_type[node["type"]],
                    f"{node['type'].title()} report",
                )
                if node["type"] == "COURSE":
                    cleanup_errors = finalize_course_report(node, report)
                elif node["type"] == "SCHOOL":
                    finalize_school_report(node, report)
                    cleanup_errors = []
                else:
                    finalize_programme_report(node, report)
                    cleanup_errors = []
            except (FileNotFoundError, OSError, RuntimeError, ValueError) as exc:
                error = str(exc)
            else:
                try:
                    store.delete_draft(draft_id)
                except RuntimeError as exc:
                    flash(
                        f"Report saved, but its review draft could not be removed: {exc}",
                        "error",
                    )
                label = node["type"].title()
                flash(
                    f"{label} aggregation finalized with user-confirmed "
                    "learning outcomes.",
                    "success",
                )
                if cleanup_errors:
                    flash(
                        "Some programme reports could not be invalidated: "
                        + "; ".join(cleanup_errors),
                        "error",
                    )
                endpoint = {
                    "COURSE": "course_detail",
                    "SCHOOL": "school_detail",
                    "PROGRAMME": "programme_detail",
                }[node["type"]]
                return redirect(
                    url_for(endpoint, **{f"{node['type'].lower()}_id": node["_id"]})
                )

        return render_template(
            "aggregation_outcomes.html",
            draft_id=draft_id,
            node=node,
            outcomes=report.get("overall_learning_outcomes", []),
            error=error,
        )

    def build_course_report(
        course: dict[str, Any],
        use_llm_outcomes: bool = False,
    ) -> dict[str, Any]:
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
                    "bloom_level": parsed.get("bloom_level"),
                }
            )
        course_report = _aggregate_course_data(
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
        if use_llm_outcomes:
            course_report["overall_learning_outcomes"] = (
                generate_course_learning_outcomes(
                    course_report["overall_learning_outcomes"],
                )
            )
        return course_report

    @app.post("/courses/<course_id>/aggregate")
    def aggregate_course(course_id: str) -> Any:
        course = find_node(course_id, "COURSE")
        if not accessible_course(course):
            abort(403)
        use_llm_outcomes = request.form.get("use_llm_outcomes") == "on"
        try:
            course_report = build_course_report(
                course,
                use_llm_outcomes=use_llm_outcomes,
            )
            draft_id = create_aggregation_draft(
                course,
                course_report,
                use_llm_outcomes,
            )
        except (FileNotFoundError, OSError, RuntimeError, ValueError) as exc:
            flash(str(exc), "error")
            return redirect(url_for("course_detail", course_id=course_id))
        return redirect(
            url_for("confirm_aggregation_outcomes", draft_id=draft_id)
        )

    def build_school_summary(
        school: dict[str, Any],
        use_llm_outcomes: bool = False,
    ) -> dict[str, Any]:
        courses = [
            course
            for course in store.list_nodes("COURSE")
            if course.get("parent_id") == school["_id"]
        ]
        if not courses:
            raise ValueError("Add at least one course to this school first.")
        normalized_courses = normalize_hierarchy_courses(
            courses,
            include_learning_outcomes=use_llm_outcomes,
        )
        summary = _aggregate_school_data(
            {
                "schema_version": 1,
                "school": {
                    "university_name": school.get("metadata", {}).get(
                        "university_name", ""
                    ),
                    "school_name": school["name"],
                },
                "courses": normalized_courses,
            }
        )
        if use_llm_outcomes:
            course_outcomes = [
                outcome
                for course in normalized_courses
                for outcome in course.get("learning_outcomes", [])
            ]
            summary["overall_learning_outcomes"] = (
                generate_school_learning_outcomes(
                    course_outcomes,
                )
            )
            if not 10 <= len(summary["overall_learning_outcomes"]) <= 15:
                raise ValueError(
                    "Generated school outcomes must contain 10 to 15 items."
                )
        validate_json_schema(summary, "school_summary.schema.json", "School report")
        return summary

    @app.post("/schools/<school_id>/aggregate")
    def aggregate_school(school_id: str) -> Any:
        if not is_admin():
            abort(403)
        school = find_node(school_id, "SCHOOL")
        use_llm_outcomes = request.form.get("use_llm_outcomes") == "on"
        try:
            summary = build_school_summary(
                school,
                use_llm_outcomes=use_llm_outcomes,
            )
            draft_id = create_aggregation_draft(
                school,
                summary,
                use_llm_outcomes,
            )
        except (FileNotFoundError, OSError, RuntimeError, ValueError) as exc:
            flash(str(exc), "error")
            return redirect(url_for("school_detail", school_id=school_id))
        return redirect(
            url_for("confirm_aggregation_outcomes", draft_id=draft_id)
        )

    def build_programme_summary(
        programme: dict[str, Any],
        use_llm_outcomes: bool = False,
    ) -> dict[str, Any]:
        _, course_ids = get_programme_courses(programme)
        courses_by_id = {
            course["_id"]: course for course in store.list_nodes("COURSE")
        }
        courses = [
            courses_by_id[course_id]
            for course_id in course_ids
            if course_id in courses_by_id
        ]
        if not courses:
            raise ValueError("Add at least one valid course to this programme first.")

        school_id = programme.get("parent_id")
        if not isinstance(school_id, str):
            raise ValueError(f"Programme '{programme['name']}' has no parent school.")
        school = find_node(school_id, "SCHOOL")
        normalized_courses = normalize_hierarchy_courses(
            courses,
            include_learning_outcomes=use_llm_outcomes,
        )

        school_summary = _aggregate_school_data(
            {
                "schema_version": 1,
                "school": {
                    "university_name": school.get("metadata", {}).get(
                        "university_name", ""
                    ),
                    "school_name": school["name"],
                },
                "courses": normalized_courses,
            }
        )
        summary: dict[str, Any] = {
            "university_name": school_summary["university_name"],
            "school_name": school_summary["school_name"],
            "programme_name": programme["name"],
            "date_created": school_summary["date_created"],
            "courses_overview": school_summary["courses_overview"],
            "programme_bloom_distribution": school_summary[
                "school_bloom_distribution"
            ],
        }
        if use_llm_outcomes:
            course_outcomes = [
                outcome
                for course in normalized_courses
                for outcome in course.get("learning_outcomes", [])
            ]
            summary["overall_learning_outcomes"] = (
                generate_programme_learning_outcomes(
                    course_outcomes,
                )
            )
            if not 10 <= len(summary["overall_learning_outcomes"]) <= 15:
                raise ValueError(
                    "Generated programme outcomes must contain 10 to 15 items."
                )
        validate_json_schema(
            summary,
            "programme_summary.schema.json",
            "Programme report",
        )
        return summary

    @app.post("/programmes/<programme_id>/aggregate")
    def aggregate_programme(programme_id: str) -> Any:
        if not is_admin():
            abort(403)
        programme = find_node(programme_id, "PROGRAMME")
        use_llm_outcomes = request.form.get("use_llm_outcomes") == "on"
        try:
            summary = build_programme_summary(
                programme,
                use_llm_outcomes=use_llm_outcomes,
            )
            draft_id = create_aggregation_draft(
                programme,
                summary,
                use_llm_outcomes,
            )
        except (FileNotFoundError, OSError, RuntimeError, ValueError) as exc:
            flash(str(exc), "error")
            return redirect(
                url_for("programme_detail", programme_id=programme_id)
            )
        return redirect(
            url_for("confirm_aggregation_outcomes", draft_id=draft_id)
        )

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
        if node["type"] == "PROGRAMME" and not is_admin():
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
        if node["type"] == "PROGRAMME" and not is_admin():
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
