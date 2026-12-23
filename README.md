# Course Summarizer

This project extracts lecture content, generates course-outline JSON and
readable PDFs, and provides a local Flask app for lecturer, course, and school
workflows. The web app currently stores structured data in local JSON files.
Its storage interface and provider selection are centralized for a future
database migration; it does **not** currently connect to MongoDB.

## Setup

```powershell
python -m pip install -r requirements.txt
```

### Configure OpenRouter

Lecture summaries use OpenRouter and require an API key. Create a key in your
OpenRouter account and set it in the current PowerShell session before starting
the app:

```powershell
$env:OPENROUTER_API_KEY = "your-api-key"
```

Keep that PowerShell session open, then start the app using the command below.

Lecture documents are sent to OpenRouter only after you check the upload
consent box. Review your institution's data policy and OpenRouter's current
privacy terms before sending any documents.

The configurable LLM endpoint, prompts, API-key resolution, and model
resolution are centralized in [`llm_config.py`](./backend_tools/llm_config.py).
The defaults use OpenRouter. For another OpenAI-compatible chat-completions
provider, set `LLM_API_URL`, `LLM_API_KEY`, and `LLM_MODEL`; existing
`LLM_URL`, `OPENROUTER_API_KEY`, and `OPENROUTER_MODEL` settings remain
supported as fallback names. Reasoning models default to a 1,024-token
reasoning budget so reasoning does not consume the full response budget before
the requested JSON is produced. Set `LLM_REASONING_MAX_TOKENS=0` to disable the
reasoning limit or use another non-negative value supported by the provider.

## Run the web app

Start the development app on this computer:

```powershell
python .\app.py
```

Open `http://127.0.0.1:5000`. The app uses a local demo role selector with
these identities:

- **Demo Lecturer** and **Demo Lecturer 2** can upload lectures, manage their
  assigned courses, move their unassigned lecture summaries into a course,
  and generate course aggregations.
- **Demo Administrator** can create schools and courses, assign demo
  lecturers, view courses without editing them, and regenerate a school
  aggregation.

This is a single-machine prototype, **not a secure multi-user service**. The
role selector is for demonstrating the workflows and is not authentication or
access control. Do not expose this app to the internet or use it for sensitive
materials without adding real identity, authorization, and deployment
security.

Courses can also generate SkillsFuture potential job-role suggestions from
their confirmed learning outcomes. The app retrieves a shortlist of Knowledge /
Ability items locally, asks the configured AI provider to assess semantic
relevance, then joins selected items to roles through their TSC_CCS codes.
Lecturers must explicitly consent before outcomes and shortlisted workbook
items are sent to the configured provider. The full workbook stays local.
The workbook is refreshed from the official SkillsFuture source every 168
hours by default and cached at
`app_data/skillsfuture/skillsfuture-framework-dataset.xlsx` (or under the
configured `LECTURE_APP_DATA_DIR`). Set `SKILLSFUTURE_DATASET_REFRESH_HOURS`
to change the refresh interval, or `SKILLSFUTURE_DATASET_URL` to use a trusted
source mirror. Lecturers review suggestions before they are saved, and can
remove suggestions or add roles from the SkillsFuture workbook catalogue. A
job-role page lists all courses
in the current user's scope that share that role.

Persistent app data defaults to the project’s `app_data/` directory. It
contains:

- `store.json`: school, course, and lecture hierarchy nodes using the
  `Instructions.md` database fields.
- `uploads/`: uploaded original lecture files.
- `drafts/`: temporary generated outlines awaiting lecturer outcome selection.
- `reports/`: generated lecture, course, and school JSON/PDF reports. If model
  output repeatedly fails validation, raw model responses and validation errors
  are saved here as `*_generation_debug.json`.

`app_data/` is excluded from Git so original lecture uploads and generated
reports are not accidentally included when sharing the source repository.
Back it up separately if you need to preserve or transfer the local app data.
Set `LECTURE_APP_DATA_DIR` to use a different local data directory. Set
`FLASK_SECRET_KEY` to a stable random value if you need sessions to survive app
restarts. The server binds to `127.0.0.1` by default; `LECTURE_APP_HOST` and
`LECTURE_APP_PORT` can change the bind address and port for trusted local
development only.

The JSON `store.json` file is the source of truth for visible schools, courses,
and lectures. Deleting a generated PDF or uploaded file alone does not remove
its saved record. The administrator dashboard displays the active data
directory so you can confirm which store the running app is using. Use the
Delete controls in the app to remove records and their associated reports and
uploads: deleting a lecture removes that lecture; deleting a course also
removes its lectures and any upload drafts assigned to it; deleting a school
removes its courses, lectures, and associated drafts. These actions are
permanent.

Python backend utilities are organized in the [`backend_tools/`](./backend_tools/)
package. It contains document extraction, outline generation, the standalone
AI-response normalizer, local storage, and PDF report rendering. The utility
functions document their purpose, inputs, and outputs in their docstrings.

### Standalone aggregation for external summarizers

Standalone aggregation is deterministic and does not call an LLM. Supervisors
can export lecture summaries to the versioned JSON contracts and use the same
aggregation functions as the web app:

```powershell
python -m backend_tools.aggregation course .\course-input.json --output .\course-summary.json
python -m backend_tools.aggregation school .\school-input.json --output .\school-summary.json
```

Course input follows
[`course_aggregation_input.schema.json`](./schema/course_aggregation_input.schema.json).
It has `schema_version: 1`, one `course` object (`course_code`,
`course_title`, `course_description`), and a non-empty `lectures` array. Each
lecture supplies `lecture_no`, `lecture_title`, `learning_outcomes`, and
`topics` (`topic` plus `subtopics`). Optional values include
`source_document`, `node_id`, and `bloom_level`.
Bloom levels are assigned from learning outcomes; topics and subtopics are
not evaluated for alignment. Example:

```json
{
  "schema_version": 1,
  "course": {
    "course_code": "CS101",
    "course_title": "Programming Fundamentals",
    "course_description": "An introduction to programming."
  },
  "lectures": [
    {
      "lecture_no": 1,
      "lecture_title": "Control Flow",
      "source_document": "lecture-1.pdf",
      "learning_outcomes": ["Explain conditional logic"],
      "topics": [
        {
          "topic": "Control flow",
          "subtopics": ["Conditionals", "Loops"]
        }
      ],
      "bloom_level": "Understand"
    }
  ]
}
```

The course result follows
[`course_summary.schema.json`](./schema/course_summary.schema.json) and
contains merged outcomes, case-insensitively merged topic names, deduplicated
subtopics, lecture coverage, included lecture identifiers, and a Bloom
distribution with the number and percentage of classified lectures at each
level. `overall_bloom_level` is the most prevalent lecture Bloom level.
Unclassified lectures are reported separately; percentages use only lectures
with a recognized Bloom level. The web app can optionally send only lecture
learning outcomes to OpenRouter to consolidate them into 10-15 distinct,
course-level outcomes; this requires selecting the consent checkbox when
generating the course report. Standalone aggregation remains deterministic.

School input follows
[`school_aggregation_input.schema.json`](./schema/school_aggregation_input.schema.json).
It has `schema_version: 1`, a `school` object, and a non-empty `courses`
array. Each course provides its code, title, and assigned lecturer, plus either:

- `lectures` in the same normalized format above, for aggregation directly
  from lecture summaries; or
- `learning_outcomes` and `bloom_level`, for aggregation without the original
  lecture records.

The school result follows
[`school_summary.schema.json`](./schema/school_summary.schema.json). Its Bloom
distribution counts each course's most prevalent lecture Bloom level and
reports the number and percentage of classified courses at each level.
Unclassified courses are reported separately. Both public Python functions are
also available as `backend_tools.aggregation.aggregate_course(data)` and
`aggregate_school(data)`. Inputs are validated with actionable errors;
unsupported schema versions are rejected rather than silently interpreted.

### Lecturer workflow

1. Select a demo lecturer identity.
2. Upload one or more PDF, `.pptx`, `.docx`, `.txt`, or supported image files.
3. Select an assigned course, or save it to the personal library and move
   it into an assigned course later.
4. Review each generated lecture summary in sequence. All learning outcomes
   are included and labeled as **Source-stated** when found in the source or
   **Generated** when inferred from lecture content. If you cancel a multi-file
   batch, its remaining unreviewed drafts are discarded.
5. Review and download the generated lecture PDF and JSON. Lecture reports
   distinguish the lecture title from the course title; the PDF labels each
   learning outcome as source-stated or generated, while JSON provenance
   records explicit or inferred outcomes. The Bloom level is displayed in the
   report and is based on learning outcomes, not topic or subtopic alignment.
6. Generate or regenerate a course aggregation from the course. Optionally
   select LLM consolidation to turn the lecture outcomes into 10-15 distinct
   course-level outcomes; only the outcomes are sent to OpenRouter. The course
   JSON follows the
   [`course_summary.schema.json`](./schema/course_summary.schema.json) schema.

Lecture outlines are generated with OpenRouter. The upload form requires
explicit consent for each document sent to the hosted service. Course-level,
school-level, and programme-level LLM consolidation each have a separate opt-in.
Follow the privacy instructions in [Configure OpenRouter](#configure-openrouter).

### Administrator workflow

1. Select **Demo Administrator**.
2. Create a school area with a school name and optional school code.
3. Create programmes inside the school with a programme name and optional
   programme code.
4. Create courses inside the school with a course code, description, and
   one or more assigned demo lecturers.
5. Open a programme and search for courses by course code to add them. Courses
   can come from any school.
6. Generate a programme PDF/JSON summary. Optionally select the OpenRouter
   consolidation checkbox to derive 10–15 programme-level learning outcomes
   from the programme courses' learning outcomes; only those outcomes are sent
   to the hosted service. Programme JSON follows the
   [`programme_summary.schema.json`](./schema/programme_summary.schema.json)
   schema and includes the Bloom distribution.
7. View each course without editing it.
8. Regenerate the school PDF/JSON at any time. School JSON follows the
   [`school_summary.schema.json`](./schema/school_summary.schema.json) schema
   and includes the Bloom distribution. Optionally select the OpenRouter
   consolidation checkbox to derive 10–15 school-level learning outcomes from
   the courses' learning outcomes; only those outcomes are sent to the hosted
   service.

### Storage and data model

[`Instructions.md`](./Instructions.md) specifies MongoDB, but also says not to
create the database yet. This implementation therefore uses a small, atomic
JSON-backed local store, not MongoDB. School, programme, course, and lecture
entries use the specified `type`, `name`, `code`, `parent_id`, `created_by`, `assigned_user_ids`,
`metadata`, `parsed_data`, `generated_pdf_url`, `created_at`, and
`updated_at` fields. IDs and demo user assignments are local strings for this
prototype. No MongoDB server or database is created. The `DataStore` interface
and provider factory are in [`storage.py`](./backend_tools/storage.py); the
current local JSON implementation is in
[`local_store.py`](./backend_tools/local_store.py). A future MongoDB adapter
can implement that interface and be selected in the factory without changing
the app's node and draft operations.

Local JSON storage is intended for one app process and demo data. The file
replacement is atomic and process-local writes are locked, but it is not a
multi-worker database and has no account security, backup service, or
cross-process transaction guarantees. Uploaded documents and generated
reports remain filesystem assets under `LECTURE_APP_DATA_DIR` even if a future
database adapter is added.

Stored node formats are described by the [`store.schema.json`](./schema/store.schema.json)
and the per-type [`school_node.schema.json`](./schema/school_node.schema.json),
[`programme_node.schema.json`](./schema/programme_node.schema.json),
[`course_node.schema.json`](./schema/course_node.schema.json), and
[`lecture_node.schema.json`](./schema/lecture_node.schema.json). The existing
[`lecture_summary.schema.json`](./schema/lecture_summary.schema.json) describes
the generated lecture outline inside a lecture node, not the whole stored node.
New node additions and updates are validated against the per-type schemas, and
generated lecture outlines are checked against the outline schema. Existing
stored records are not automatically migrated. Schemas are loaded for each
validation, so updates apply to subsequent node writes and lecture generations.

### Bloom levels

Each lecture's Bloom level is taken from its learning outcomes. Topics and
subtopics are not classified or checked for alignment. Course and school
reports aggregate the existing lecture and course levels without computing
alignment.

### Tests

Run the local workflow tests with:

```powershell
python -m unittest discover -s tests -v
```

They cover role access, CSRF form checks, text extraction, upload with a mocked
LLM response, persistence after reopening the JSON store, moving personal
lectures into a course, unique course lecture numbering, and course/school
aggregation output.

## Usage

### Extract a document to JSON

Write JSON beside the input file:

```powershell
python -m backend_tools.DocumentParser .\lecture.pdf
```

Choose an output path:

```powershell
python -m backend_tools.DocumentParser .\lecture.pptx --output .\output\lecture.json
```

Supported inputs are PDF, Word (`.docx`), PowerPoint (`.pptx`), UTF-8 text
(`.txt`), and common image files. Scanned PDF pages still need OCR before
page-level text blocks can be extracted.

Parse a standalone image:

```powershell
python -m backend_tools.DocumentParser .\chart.png
```

## Generate a course outline from a lecture

The end-to-end generator extracts a PDF, DOCX, PPTX, image, or
`backend_tools.DocumentParser` JSON file, then asks OpenRouter to structure its
contents. Set an API key and explicitly opt in to sending the lecture:

```powershell
$env:OPENROUTER_API_KEY = "your-api-key"
python -m backend_tools.LectureJsonGenerator .\lecture.pdf --allow-remote
```

By default this writes `lecture_course.json` and `lecture_course.pdf`. To use
another model or choose output paths:

```powershell
python -m backend_tools.LectureJsonGenerator .\lecture.pdf --allow-remote `
  --model openrouter/free `
  --output .\output\lecture.json --pdf-output .\output\lecture.pdf
```

The generator marks each field as `explicit`, `inferred`, or
`unknown`, includes page/slide references and verbatim evidence quotes, and
checks those quotes against extracted text before writing results. Missing
information is left `null` or as an empty list rather than guessed. Treat
inferred outcomes and Bloom levels as drafts for human review. Outcomes remain
in the report and are labeled source-stated or generated from their provenance.
Bloom level aliases are normalized to the canonical names Remember, Understand,
Apply, Analyze, Evaluate, and Create. If provenance
is unavailable for a field, its provenance entry may be omitted, null, or
empty. Any provenance entry that is supplied is still checked against the
outline path and source evidence. If an invalid path remains after a
schema-constrained retry, the error identifies a local diagnostic JSON
containing both model responses and validation errors.
These diagnostics can include lecture content; keep them local and do not share
them without reviewing their contents.

To choose a diagnostic location when running the CLI, pass
`--debug-output .\output\model-debug.json`. By default, a diagnostic is saved
beside the input document only when generated output fails validation.

The model defaults to `openrouter/free`. For long lectures, increase
`--max-input-characters` if needed; the generator rejects oversized content
rather than silently truncating it. To generate JSON without a PDF, pass
`--no-pdf`. The output shape is described in
[`lecture_summary.schema.json`](./schema/lecture_summary.schema.json). Each JSON
includes a `learning_outcome_assessments` entry for every outcome, and the
lecture report shows each level plus a distribution chart.

### OpenRouter model and privacy

For public or otherwise approved lecture materials, the generator uses
OpenRouter's free-model router by default. This requires an OpenRouter account
and API key;
"free" means a free model tier and may have changing model availability,
quotas, or rate limits. The router may send your prompt to the selected
underlying model provider. Review both OpenRouter's and that model provider's
current data terms before use. Do not use this mode for private university
slides unless your institution approves sending them to those services.

Set the key only in the current PowerShell session, then explicitly opt in for
each remote run:

```powershell
$env:OPENROUTER_API_KEY = "your-api-key"
python -m backend_tools.LectureJsonGenerator .\public-lecture.pdf `
  --allow-remote
```

The default remote model is `openrouter/free`. You can configure another
currently available model without editing the source:

```powershell
$env:OPENROUTER_MODEL = "provider/model:free"
python -m backend_tools.LectureJsonGenerator .\public-lecture.pdf --allow-remote
```

Always check the selected model's pricing: a custom model may be paid even
though the default `openrouter/free` route is intended for free models.

Configure the model with `OPENROUTER_MODEL` or `--model`. The API key is
environment-variable-only and is never written to output files. OpenRouter
requires `--allow-remote` for every CLI run and an explicit checkbox for every
web upload.

See the [OpenRouter free-model router](https://openrouter.ai/openrouter/free),
[current free model catalog](https://openrouter.ai/models?fmt=table&free=true),
and [privacy policy](https://openrouter.ai/privacy); confirm current model
availability and data terms before sending any documents.

The course JSON schema is (`source_document` is added by the generator):

```json
{
  "course_title": "Course title",
  "course_code": "COURSE 101",
  "lecture_no": 1,
  "learning_outcomes": ["A measurable learning outcome"],
  "topics": [
    {
      "topic": "Main topic",
      "subtopics": ["A subtopic"]
    }
  ],
  "bloom_level": {
    "level": "Analyze",
    "bloom_description": "What learners do at this Bloom level in the lecture."
  },
  "provenance": [
    {
      "field": "learning_outcomes[0]",
      "status": "inferred",
      "evidence": [
        {
          "source": "page:2",
          "quote": "A verbatim excerpt from the lecture."
        }
      ]
    }
  ]
}
```

The JSON contains `source`, `format`, `metadata`, and `content`. PDF content is
organized by page, PowerPoint content by slide, and Word content by paragraph
and table. Supported image files include PNG, JPEG, TIFF, BMP, GIF, and WebP.
Standalone and embedded images are represented as `type: "image"` blocks with
image dimensions and `children`. OCR text appears as `type: "text"` children;
likely charts may also have a `type: "chart"` child containing the detected
text labels. Chart identification is a local visual heuristic, not a guarantee
or interpretation of chart meaning.

PDF pages also include a `blocks` list classified as `heading`, `paragraph`,
`bullet_point`, `table`, or `image`. Inferred table rows use
`table_header` for an initial row that looks like labels and `table_data` for
the remaining rows. The original page-level `text` is retained. PDF block types
are inferred from extracted text and layout, so verify table/header
classifications for complex documents. Image OCR runs locally using the
RapidOCR package's model files; no remote vision service is used. On scanned
PDF pages, OCR results appear under the image block and do not replace the
page-level `text`. Chart identification is heuristic and does not interpret
chart meaning. Legacy `.doc` and `.ppt` files are not supported.
