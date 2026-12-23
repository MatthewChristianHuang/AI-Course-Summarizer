"""SkillsFuture data retrieval, AI-assisted matching, and job-role crosswalk."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import heapq
import json
import logging
import math
import os
from pathlib import Path
import re
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from uuid import uuid4
import zipfile

from backend_tools.llm_client import chat_completion_content
from backend_tools.llm_config import (
    SKILLSFUTURE_MATCHING_PROMPT,
    api_key as configured_api_key,
    model_name,
)


_DATASET_URL = (
    "https://file.go.gov.sg/"
    "jobsandskills-skillsfuture-skills-framework-dataset.xlsx"
)
_DATASET_FILENAME = "skillsfuture-framework-dataset.xlsx"
_DOWNLOAD_TIMEOUT_SECONDS = 60
_MAX_DOWNLOAD_BYTES = 30 * 1024 * 1024
_DEFAULT_REFRESH_HOURS = 168
_RETRIEVAL_THRESHOLD = 0.07
_RETRIEVAL_PER_OUTCOME = 8
_MAX_JOB_ROLES = 15
_MAX_LEARNING_OUTCOMES = 40
_MAX_AI_INPUT_CHARACTERS = 100_000
_MIN_AI_RELEVANCE = 0.65
_TOKEN_PATTERN = re.compile(r"[a-z0-9]+")
_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "can", "for", "from",
    "how", "in", "into", "is", "of", "on", "or", "that", "the", "their",
    "this", "to", "using", "with",
}
_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class _Role:
    role_id: str
    job_role: str
    sector: str
    track: str


@dataclass(frozen=True)
class _DatasetIndex:
    roles_by_code: dict[str, tuple[_Role, ...]]
    all_roles: tuple[_Role, ...]
    inverse_document_frequency: dict[str, float]
    document_count: int


def _role_id(sector: str, track: str, job_role: str) -> str:
    identity = "\0".join(
        (sector.casefold().strip(), track.casefold().strip(), job_role.casefold().strip())
    )
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def _dataset_path(data_dir: Path) -> Path:
    directory = data_dir / "skillsfuture"
    directory.mkdir(parents=True, exist_ok=True)
    return directory / _DATASET_FILENAME


def _download_dataset(path: Path) -> None:
    url = os.environ.get("SKILLSFUTURE_DATASET_URL", _DATASET_URL)
    request = Request(url, headers={"User-Agent": "AI-Course-Summarizer/1.0"})
    temporary_path = path.with_name(f".{path.stem}.{uuid4().hex}.tmp")
    try:
        with urlopen(request, timeout=_DOWNLOAD_TIMEOUT_SECONDS) as response:
            content = response.read(_MAX_DOWNLOAD_BYTES + 1)
        if len(content) > _MAX_DOWNLOAD_BYTES:
            raise RuntimeError(
                f"The SkillsFuture dataset exceeds the "
                f"{_MAX_DOWNLOAD_BYTES // (1024 * 1024)} MB download limit."
            )
        temporary_path.write_bytes(content)
        if not zipfile.is_zipfile(temporary_path):
            raise RuntimeError(
                "The downloaded SkillsFuture file is not a valid XLSX workbook."
            )
        os.replace(temporary_path, path)
    except HTTPError as exc:
        temporary_path.unlink(missing_ok=True)
        raise RuntimeError(
            f"Could not download the SkillsFuture dataset (HTTP {exc.code})."
        ) from exc
    except URLError as exc:
        temporary_path.unlink(missing_ok=True)
        raise RuntimeError(
            f"Could not reach the SkillsFuture dataset: {exc.reason}."
        ) from exc
    except OSError as exc:
        temporary_path.unlink(missing_ok=True)
        raise RuntimeError(
            f"Could not save the SkillsFuture dataset: {exc}."
        ) from exc
    except RuntimeError:
        temporary_path.unlink(missing_ok=True)
        raise


def _dataset_needs_refresh(path: Path, now: float | None = None) -> bool:
    raw_hours = os.environ.get(
        "SKILLSFUTURE_DATASET_REFRESH_HOURS",
        str(_DEFAULT_REFRESH_HOURS),
    )
    try:
        refresh_hours = int(raw_hours)
    except ValueError as exc:
        raise ValueError(
            "SKILLSFUTURE_DATASET_REFRESH_HOURS must be a positive integer."
        ) from exc
    if refresh_hours < 1:
        raise ValueError(
            "SKILLSFUTURE_DATASET_REFRESH_HOURS must be a positive integer."
        )
    if not path.is_file():
        return True
    current_time = time.time() if now is None else now
    return current_time - path.stat().st_mtime >= refresh_hours * 60 * 60


def _ensure_dataset(path: Path, now: float | None = None) -> None:
    if _dataset_needs_refresh(path, now):
        _download_dataset(path)


def _tokenize(text: str) -> frozenset[str]:
    return frozenset(
        token
        for token in _TOKEN_PATTERN.findall(text.casefold())
        if (len(token) > 2 or token in {"ai", "it"})
        and token not in _STOPWORDS
    )


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _headers(worksheet: Any) -> dict[str, int]:
    try:
        names = next(worksheet.iter_rows(min_row=1, max_row=1, values_only=True))
    except StopIteration as exc:
        raise ValueError(f"SkillsFuture sheet '{worksheet.title}' has no header row.") from exc
    return {
        _text(name).casefold(): index
        for index, name in enumerate(names)
        if _text(name)
    }


def _column(headers: dict[str, int], name: str, sheet_name: str) -> int:
    index = headers.get(name.casefold())
    if index is None:
        raise ValueError(
            f"SkillsFuture sheet '{sheet_name}' is missing the '{name}' column."
        )
    return index


def _row_value(row: tuple[Any, ...], index: int) -> Any:
    return row[index] if index < len(row) else None


@lru_cache(maxsize=2)
def _load_index(path: str, modified_ns: int) -> _DatasetIndex:
    del modified_ns
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise RuntimeError(
            "SkillsFuture matching requires openpyxl. Install dependencies with: "
            "pip install -r requirements.txt"
        ) from exc

    try:
        workbook = load_workbook(path, read_only=True, data_only=True)
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"Could not read the SkillsFuture workbook: {exc}") from exc

    try:
        sheets = {name.casefold(): name for name in workbook.sheetnames}
        role_sheet_name = sheets.get("job role_tsc_ccs")
        ka_sheet_name = sheets.get("tsc_ccs_k&a")
        if not role_sheet_name or not ka_sheet_name:
            raise ValueError(
                "The SkillsFuture workbook must contain 'Job Role_TSC_CCS' "
                "and 'TSC_CCS_K&A' sheets."
            )

        role_sheet = workbook[role_sheet_name]
        role_headers = _headers(role_sheet)
        role_code_index = _column(role_headers, "TSC_CCS Code", role_sheet_name)
        role_name_index = _column(role_headers, "Job Role", role_sheet_name)
        sector_index = _column(role_headers, "Sector", role_sheet_name)
        track_index = _column(role_headers, "Track", role_sheet_name)
        roles_by_code: dict[str, set[_Role]] = {}
        all_roles: set[_Role] = set()
        for row in role_sheet.iter_rows(min_row=2, values_only=True):
            code = _text(_row_value(row, role_code_index))
            job_role = _text(_row_value(row, role_name_index))
            if not code or not job_role:
                continue
            sector = _text(_row_value(row, sector_index))
            track = _text(_row_value(row, track_index))
            role = _Role(_role_id(sector, track, job_role), job_role, sector, track)
            roles_by_code.setdefault(code, set()).add(role)
            all_roles.add(role)

        ka_sheet = workbook[ka_sheet_name]
        ka_headers = _headers(ka_sheet)
        code_index = _column(ka_headers, "TSC_CCS Code", ka_sheet_name)
        item_index = _column(ka_headers, "Knowledge / Ability Items", ka_sheet_name)
        title_index = _column(ka_headers, "TSC_CCS Title", ka_sheet_name)
        description_index = _column(
            ka_headers, "TSC_CCS Description", ka_sheet_name
        )
        proficiency_index = _column(
            ka_headers, "Proficiency Description", ka_sheet_name
        )
        document_frequency: Counter[str] = Counter()
        document_count = 0
        for row in ka_sheet.iter_rows(min_row=2, values_only=True):
            code = _text(_row_value(row, code_index))
            item = _text(_row_value(row, item_index))
            if not item or code not in roles_by_code:
                continue
            searchable_text = " ".join(
                (
                    item,
                    _text(_row_value(row, title_index)),
                    _text(_row_value(row, description_index)),
                    _text(_row_value(row, proficiency_index)),
                )
            )
            tokens = _tokenize(searchable_text)
            if not tokens:
                continue
            document_frequency.update(tokens)
            document_count += 1
        if not document_count:
            raise ValueError(
                "The SkillsFuture workbook contains no K&A items mapped to job roles."
            )

        inverse_document_frequency = {
            token: math.log1p(
                (document_count - frequency + 0.5) / (frequency + 0.5)
            )
            for token, frequency in document_frequency.items()
        }
        return _DatasetIndex(
            roles_by_code={
                code: tuple(sorted(roles, key=lambda role: role.job_role.casefold()))
                for code, roles in roles_by_code.items()
            },
            all_roles=tuple(
                sorted(
                    all_roles,
                    key=lambda role: (
                        role.job_role.casefold(),
                        role.sector.casefold(),
                        role.track.casefold(),
                    ),
                )
            ),
            inverse_document_frequency=inverse_document_frequency,
            document_count=document_count,
        )
    finally:
        workbook.close()


def job_role_options(data_dir: Path) -> list[dict[str, str]]:
    """Return unique job roles from the current SkillsFuture workbook."""
    workbook_path = _dataset_path(data_dir)
    _ensure_dataset(workbook_path)
    stat = workbook_path.stat()
    index = _load_index(str(workbook_path), stat.st_mtime_ns)
    return [
        {
            "role_id": role.role_id,
            "job_role": role.job_role,
            "sector": role.sector,
            "track": role.track,
        }
        for role in index.all_roles
    ]


def _matched_records(
    workbook_path: Path,
    index: _DatasetIndex,
    query_tokens: dict[str, frozenset[str]],
) -> dict[str, list[dict[str, Any]]]:
    from openpyxl import load_workbook

    workbook = load_workbook(workbook_path, read_only=True, data_only=True)
    try:
        sheet_name = next(
            name for name in workbook.sheetnames if name.casefold() == "tsc_ccs_k&a"
        )
        worksheet = workbook[sheet_name]
        headers = _headers(worksheet)
        code_index = _column(headers, "TSC_CCS Code", sheet_name)
        item_index = _column(headers, "Knowledge / Ability Items", sheet_name)
        title_index = _column(headers, "TSC_CCS Title", sheet_name)
        description_index = _column(headers, "TSC_CCS Description", sheet_name)
        proficiency_index = _column(
            headers, "Proficiency Description", sheet_name
        )
        classification_index = _column(
            headers, "Knowledge / Ability Classification", sheet_name
        )

        query_norms = {
            outcome: math.sqrt(
                sum(index.inverse_document_frequency.get(token, 0.0) ** 2 for token in tokens)
            )
            for outcome, tokens in query_tokens.items()
        }
        matches: dict[str, list[tuple[float, int, dict[str, Any]]]] = {
            outcome: [] for outcome in query_tokens
        }
        seen: set[tuple[str, str, str]] = set()
        sequence = 0

        for row in worksheet.iter_rows(min_row=2, values_only=True):
            code = _text(_row_value(row, code_index))
            item = _text(_row_value(row, item_index))
            roles = index.roles_by_code.get(code)
            if not item or not roles:
                continue
            classification = _text(_row_value(row, classification_index))
            record_key = (code, item, classification)
            if record_key in seen:
                continue
            seen.add(record_key)
            title = _text(_row_value(row, title_index))
            description = _text(_row_value(row, description_index))
            proficiency_description = _text(
                _row_value(row, proficiency_index)
            )
            tokens = _tokenize(
                " ".join((item, title, description, proficiency_description))
            )
            if not tokens:
                continue
            token_weights = {
                token: index.inverse_document_frequency.get(token, 0.0)
                for token in tokens
            }
            document_norm = math.sqrt(
                sum(weight * weight for weight in token_weights.values())
            )
            if not document_norm:
                continue

            sequence += 1
            for outcome, terms in query_tokens.items():
                query_norm = query_norms[outcome]
                if not query_norm:
                    continue
                dot_product = sum(
                    index.inverse_document_frequency[token] ** 2
                    for token in terms.intersection(tokens)
                    if token in index.inverse_document_frequency
                )
                score = dot_product / (query_norm * document_norm)
                if score < _RETRIEVAL_THRESHOLD:
                    continue
                result = {
                    "knowledge_ability_item": item,
                    "tsc_code": code,
                    "tsc_title": title,
                    "tsc_description": description,
                    "proficiency_description": proficiency_description,
                    "classification": classification,
                    "match_score": round(score, 4),
                    "roles": roles,
                }
                heap = matches[outcome]
                entry = (score, sequence, result)
                if len(heap) < _RETRIEVAL_PER_OUTCOME:
                    heapq.heappush(heap, entry)
                elif score > heap[0][0]:
                    heapq.heapreplace(heap, entry)

        return {
            outcome: [
                entry[2]
                for entry in sorted(heap, key=lambda entry: (-entry[0], entry[1]))
            ]
            for outcome, heap in matches.items()
        }
    finally:
        workbook.close()


def recommend_job_roles(
    learning_outcomes: list[str],
    data_dir: Path,
) -> list[dict[str, Any]]:
    """Use AI to match outcomes to retrieved K&A items and their linked roles."""
    if not learning_outcomes or any(
        not isinstance(outcome, str) or not outcome.strip()
        for outcome in learning_outcomes
    ):
        raise ValueError("The course must have non-empty learning outcomes first.")
    if len(learning_outcomes) > _MAX_LEARNING_OUTCOMES:
        raise ValueError(
            f"The course can have at most {_MAX_LEARNING_OUTCOMES} learning "
            "outcomes for SkillsFuture AI matching."
        )

    workbook_path = _dataset_path(data_dir)
    _ensure_dataset(workbook_path)
    stat = workbook_path.stat()
    index = _load_index(str(workbook_path), stat.st_mtime_ns)
    query_tokens = {}
    for outcome in learning_outcomes:
        tokens = _tokenize(outcome)
        if tokens:
            query_tokens[outcome] = tokens
    if not query_tokens:
        raise ValueError(
            "The course learning outcomes do not contain searchable skills or concepts."
        )

    matched_by_outcome = _matched_records(workbook_path, index, query_tokens)
    candidates_by_id: dict[str, tuple[int, str, dict[str, Any]]] = {}
    ai_input: list[dict[str, Any]] = []
    for outcome_index, outcome in enumerate(learning_outcomes):
        records = matched_by_outcome.get(outcome, [])
        if not records:
            continue
        candidates = []
        for candidate_index, record in enumerate(records):
            candidate_id = f"outcome-{outcome_index}-candidate-{candidate_index}"
            candidates_by_id[candidate_id] = (outcome_index, outcome, record)
            candidates.append(
                {
                    "candidate_id": candidate_id,
                    "knowledge_ability_item": record["knowledge_ability_item"],
                    "tsc_code": record["tsc_code"],
                    "tsc_title": record["tsc_title"],
                    "tsc_description": record["tsc_description"][:300],
                    "proficiency_description": record[
                        "proficiency_description"
                    ][:300],
                    "classification": record["classification"],
                }
            )
        ai_input.append(
            {
                "outcome_index": outcome_index,
                "learning_outcome": outcome,
                "candidates": candidates,
            }
        )
    if not candidates_by_id:
        return []

    encoded_input = json.dumps(ai_input, ensure_ascii=False)
    if len(encoded_input) > _MAX_AI_INPUT_CHARACTERS:
        raise ValueError(
            "The SkillsFuture candidate set is too large to send to the "
            "configured AI provider. Reduce the number or length of learning outcomes."
        )
    selected_api_key = configured_api_key()
    if not selected_api_key:
        raise ValueError(
            "Set LLM_API_KEY or OPENROUTER_API_KEY before using AI SkillsFuture matching."
        )
    messages = [
        {"role": "system", "content": SKILLSFUTURE_MATCHING_PROMPT},
        {"role": "user", "content": encoded_input},
    ]
    completion = chat_completion_content(
        messages,
        model_name(),
        selected_api_key,
        timeout=120,
        max_tokens=3000,
        include_reasoning_options=True,
    )
    try:
        ai_result = json.loads(completion)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            "The AI provider returned invalid JSON for SkillsFuture matching."
        ) from exc
    if not isinstance(ai_result, dict) or not isinstance(
        ai_result.get("matches"), list
    ):
        raise RuntimeError(
            "The AI provider returned an invalid SkillsFuture matching response."
        )

    roles: dict[str, dict[str, Any]] = {}
    seen_matches: set[str] = set()
    seen_outcomes: set[int] = set()
    for outcome_matches in ai_result["matches"]:
        if not isinstance(outcome_matches, dict):
            raise RuntimeError(
                "The AI provider returned an invalid SkillsFuture match entry."
            )
        outcome_index = outcome_matches.get("outcome_index")
        selected_candidates = outcome_matches.get("candidates")
        if (
            isinstance(outcome_index, bool)
            or not isinstance(outcome_index, int)
            or not 0 <= outcome_index < len(learning_outcomes)
            or not isinstance(selected_candidates, list)
            or len(selected_candidates) > 3
        ):
            raise RuntimeError(
                "The AI provider returned an invalid SkillsFuture outcome index."
            )
        if outcome_index in seen_outcomes:
            raise RuntimeError(
                "The AI provider returned duplicate SkillsFuture outcome matches."
            )
        seen_outcomes.add(outcome_index)
        outcome = learning_outcomes[outcome_index]
        for selected in selected_candidates:
            if not isinstance(selected, dict):
                raise RuntimeError(
                    "The AI provider returned an invalid selected candidate."
                )
            candidate_id = selected.get("candidate_id")
            if not isinstance(candidate_id, str):
                raise RuntimeError(
                    "The AI provider returned an invalid SkillsFuture candidate ID."
                )
            candidate = candidates_by_id.get(candidate_id)
            if candidate is None or candidate[0] != outcome_index:
                raise RuntimeError(
                    "The AI provider selected a candidate that was not supplied "
                    "for its learning outcome."
                )
            relevance = selected.get("relevance")
            reason = selected.get("reason")
            if (
                isinstance(relevance, bool)
                or not isinstance(relevance, (int, float))
                or not math.isfinite(relevance)
                or not 0 <= relevance <= 1
                or not isinstance(reason, str)
                or not reason.strip()
                or len(reason) > 300
            ):
                raise RuntimeError(
                    "The AI provider returned invalid SkillsFuture match details."
                )
            if relevance < _MIN_AI_RELEVANCE or candidate_id in seen_matches:
                continue
            seen_matches.add(candidate_id)
            record = candidate[2]
            for role in record["roles"]:
                role_result = roles.setdefault(
                    role.role_id,
                    {
                        "role_id": role.role_id,
                        "job_role": role.job_role,
                        "sector": role.sector,
                        "track": role.track,
                        "source": "skillsfuture",
                        "match_score": 0.0,
                        "matched_outcomes": set(),
                        "matched_items": {},
                    },
                )
                role_result["match_score"] = max(
                    role_result["match_score"], relevance
                )
                role_result["matched_outcomes"].add(outcome)
                item_key = (
                    outcome,
                    record["tsc_code"],
                    record["knowledge_ability_item"],
                    record["classification"],
                )
                role_result["matched_items"][item_key] = {
                    "knowledge_ability_item": record["knowledge_ability_item"],
                    "tsc_code": record["tsc_code"],
                    "tsc_title": record["tsc_title"],
                    "classification": record["classification"],
                    "matched_outcome": outcome,
                    "match_score": round(relevance, 4),
                    "match_reason": reason.strip(),
                }

    ranked_roles = sorted(
        roles.values(),
        key=lambda role: (-role["match_score"], role["job_role"].casefold()),
    )[:_MAX_JOB_ROLES]
    results = []
    for role in ranked_roles:
        matched_items = sorted(
            role["matched_items"].values(),
            key=lambda item: (
                -item["match_score"],
                item["knowledge_ability_item"],
                item["matched_outcome"],
            ),
        )[:3]
        results.append(
            {
                **role,
                "match_score": round(role["match_score"], 4),
                "matched_outcomes": sorted(role["matched_outcomes"]),
                "matched_items": matched_items,
            }
        )
    _LOGGER.info(
        "SkillsFuture AI matching indexed %s mapped K&A items and suggested %s job roles.",
        index.document_count,
        len(results),
    )
    return results
