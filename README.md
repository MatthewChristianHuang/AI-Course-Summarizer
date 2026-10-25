# Course Summarizer

This project extracts lecture content, generates course-outline JSON and
readable PDFs, and provides a local Flask app for lecturer, course, and school
workflows. The web app stores its data in local JSON files. It does **not**
connect to or create a MongoDB database.

## Setup

```powershell
python -m pip install -r requirements.txt
```

### Install Ollama on Windows

Ollama is the local app that runs an AI model on your computer. The model is
downloaded separately after Ollama is installed.

1. Go to the [official Ollama for Windows download page](https://ollama.com/download/windows)
   and download and run the installer.
2. Open a new PowerShell window and download the default model:

   ```powershell
   ollama pull llama3.1 ```

   The model download can take a while and uses several gigabytes of disk space.
3. Confirm it is installed:

   ```powershell
   ollama list
   ```

Ollama normally runs in the background after installation. Keep it running while
using the app; then start the app with the command below. If PowerShell says
`ollama` is not recognized, finish the installation and open a new terminal.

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

Python backend utilities are organized in the [`backend_tools/`](./backend_tools/)
package. It contains document extraction, outline generation, the standalone
AI-response normalizer, local storage, and PDF report rendering. The utility
functions document their purpose, inputs, and outputs in their docstrings.

### Standalone aggregation for external summarizers

Aggregation is deterministic and independent of the lecture-generation model.
Supervisors can export their own lecture summaries to the versioned JSON
contracts and use the same aggregation functions as the web app:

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
`source_document`, `node_id`, a prewritten `summary`, `bloom_level`, and
`bloom_alignment` (`is_aligned` and `alignment_percent`). Example:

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
      "summary": "Introduces conditionals and loops.",
      "bloom_level": "Understand",
      "bloom_alignment": {
        "is_aligned": true,
        "alignment_percent": 100
      }
    }
  ]
}
```

The course result follows
[`course_summary.schema.json`](./schema/course_summary.schema.json) and
contains merged outcomes, case-insensitively merged topic names, deduplicated
subtopics, lecture coverage, Bloom results, and included lecture identifiers.
It also includes a concise summary assembled from the supplied lecture summary
strings; this text is concatenated, not regenerated.

School input follows
[`school_aggregation_input.schema.json`](./schema/school_aggregation_input.schema.json).
It has `schema_version: 1`, a `school` object, and a non-empty `courses`
array. Each course provides its code, title, and assigned lecturer, plus
either:

- `lectures` in the same normalized format above, for aggregation directly
  from lecture summaries; or
- `course_summary`, containing `overall_learning_outcomes` and
  `overall_bloom_alignment`, for consuming an existing course report without
  the original lecture records.

The school result follows
[`school_summary.schema.json`](./schema/school_summary.schema.json). Bloom
distribution counts courses, not lectures. Both public Python functions are
also available as `backend_tools.aggregation.aggregate_course(data)` and
`aggregate_school(data)`. Inputs are validated with actionable errors;
unsupported schema versions are rejected rather than silently interpreted.

### Lecturer workflow

1. Select a demo lecturer identity.
2. Upload a PDF, `.pptx`, `.docx`, `.txt`, or supported image file.
3. Select an assigned course, or save it to the personal library and move
   it into an assigned course later.
4. Review the generated learning outcome suggestions, select one or more, and
   optionally add your own outcomes one per line before creating the summary.
5. Review and download the generated lecture PDF and JSON. Lecture reports
   distinguish the lecture title from the course title, include the course
   description, summary, learning outcomes, topics and subtopics, Bloom level,
   topic/subtopic alignment estimates, and source evidence in the JSON.
6. Generate or regenerate a course aggregation from the course. The
   course JSON follows the
   [`course_summary.schema.json`](./schema/course_summary.schema.json) schema.

The lecture outline is generated by the existing configured LLM workflow.
Local Ollama is the default and must be running with the configured model. If
`LECTURE_LLM_PROVIDER=openrouter`, the upload form requires explicit consent
for each document sent to the hosted provider. Follow the privacy instructions
in [Optional free OpenRouter API](#optional-free-openrouter-api).

### Administrator workflow

1. Select **Demo Administrator**.
2. Create a school area with university name, school name, and optional school
   learning outcomes.
3. Create courses inside the school with a course code, description, and
   one or more assigned demo lecturers.
4. View each course without editing it.
5. Regenerate the school PDF/JSON at any time. School JSON follows the
   [`school_summary.schema.json`](./schema/school_summary.schema.json) schema
   and includes the Bloom distribution.

### Storage and data model

[`Instructions.md`](./Instructions.md) specifies MongoDB, but also says not to
create the database yet. This implementation therefore uses a small, atomic JSON-backed local
store, not MongoDB. School, course, and lecture entries use the specified
`type`, `name`, `code`, `parent_id`, `created_by`, `assigned_user_ids`,
`metadata`, `parsed_data`, `generated_pdf_url`, `created_at`, and
`updated_at` fields. IDs and demo user assignments are local strings for this
prototype. No MongoDB server or database is created.

Local JSON storage is intended for one app process and demo data. The file
replacement is atomic and process-local writes are locked, but it is not a
multi-worker database and has no account security, backup service, or
cross-process transaction guarantees.

### Bloom alignment

The app estimates topic and subtopic alignment using a small local action-verb
mapping and the selected Bloom level. It reports the exact-match percentage
among descriptions containing recognized verbs; descriptions without a
recognized action verb are marked unassessed, not guessed. This is a
transparent heuristic, not a validated pedagogical assessment. Reports
explicitly describe the heuristic and should be reviewed by a lecturer. School
reports derive alignment from the current lecture records, even if a lecturer
has not generated or refreshed the course aggregation yet.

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
`backend_tools.DocumentParser` JSON file, then asks the configured local or hosted LLM to
structure its contents. Install [Ollama](https://ollama.com/) and download a
model to use the private local mode:

```powershell
ollama pull llama3.1
python -m backend_tools.LectureJsonGenerator .\lecture.pdf
```

By default this writes `lecture_course.json` and `lecture_course.pdf`. To use
another installed model or choose output paths:

```powershell
python -m backend_tools.LectureJsonGenerator .\lecture.pdf --model llama3.1 `
  --output .\output\lecture.json --pdf-output .\output\lecture.pdf
```

Ollama is the private default: it contacts only the local server
(`localhost:11434`) and refuses non-loopback server URLs. The generator marks
each field as `explicit`, `inferred`, or
`unknown`, includes page/slide references and verbatim evidence quotes, and
checks those quotes against extracted text before writing results. Missing
information is left `null` or as an empty list rather than guessed. Treat
inferred outcomes and Bloom levels as drafts for human review. If provenance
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

The model defaults to `llama3.1`. For long lectures, increase
`--max-input-characters` if needed; the generator rejects oversized content
rather than silently truncating it. To generate JSON without a PDF, pass
`--no-pdf`. The output shape is described in
[`course_lecture.schema.json`](./schema/course_lecture.schema.json).

### Optional free OpenRouter API

For public or otherwise approved lecture materials, the generator can use
OpenRouter's free-model router. This requires an OpenRouter account and API key;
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
  --provider openrouter --allow-remote
```

The default remote model is `openrouter/free`. You can configure another
currently available model without editing the source:

```powershell
$env:OPENROUTER_MODEL = "provider/model:free"
$env:LECTURE_LLM_PROVIDER = "openrouter"
python -m backend_tools.LectureJsonGenerator .\public-lecture.pdf --allow-remote
```

Always check the selected model's pricing: a custom model may be paid even
though the default `openrouter/free` route is intended for free models.

Configuration is available through `LECTURE_LLM_PROVIDER`, `OPENROUTER_MODEL`,
`OPENROUTER_API_KEY`, `OLLAMA_MODEL`, and `OLLAMA_URL`. Provider and model are
also configurable with `--provider` and `--model`; the API key is environment
variable only and is never written to output files. Ollama remains the default;
OpenRouter requires `--allow-remote` even when selected through an environment
variable.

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
