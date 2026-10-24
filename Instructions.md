#Use Cases

1) As a lecturer, I want to be able to get a summary of my lecture slide, so I can determine whether my slides are aligned with the lecture's learning goals.

A lecturer should be able to:
1. Enter the app
2. Upload the lecture slides (pptx, word, txt, pdf, etc.)
3. Be able to pick generated learning outcomes or input learning outcomes, if none exist in the lecture slides
4. Receive a pdf output with uniform structure, containing course code, course name, course description, lecture number, lecture summary, learning outcomes, topics, subtopics, bloom levels and whether or not it is bloom aligned with the learning outcomes
5. View it again even if the lecturer exits the app

2) As a lecturer, I want to be able to get an aggregation of my course slides, so that I can see the summary of my course.

A lecturer should be able to:
1. Create an area where all lecture slides of the same course can be put together
2. Upload lecture slides in this area and read their individual generated pdfs
3. Move a previously uploaded lecture slide not in the area into the area, along with its information
4. When all lecture slides are uploaded and generated pdfs, be able to get an aggregation of the pdfs into one similarly structured pdf containing, course code, course name, course description, course summary, overall learning outcomes, all topics and subtopics, and bloom levels and alignment.
5. Save the area and outputs
6. Make multiple areas for multiple courses the lecturer handles

3) As an university administrator, I want to be able to get an aggregation of a single school's courses, so I can get a summary of the school's goals and learning outcomes.

A university administrator should be able to:
1. Create an area where all courses belonging to a school can be put in
2. Put in courses into the area
3. Generate a pdf containing, univeristy name, school name, date created, learning outcomes, bloom levels and alignment, and course names
4. Create a new area for a new course and put it into the school's area
5. Assign the new course area to a lecturer, so that they can upload their lecture slides.
6. Regenerate the pdf output whenever
7. View into individual course area without editing them 


#Technical Stack

Python Flask
MongoDB

#Database Specification

{
  "_id": { "$oid": "660a24df9f1d2c001a8b4700" },
  
  // 1. Core Hierarchy Properties
  "type": "COURSE", // Allowed: "SCHOOL" | "COURSE" | "LECTURE"
  "name": "Introduction to Computer Science",
  "code": "CS101", // Optional: e.g. "CS101" for courses, "CS-DEPT" for schools
  "parent_id": { "$oid": "660a221f9f1d2c001a8b4590" }, // Points to parent SCHOOL (or NULL if top-level)
  
  // 2. Access Control
  "created_by": { "$oid": "660a1f2b9f1d2c001a8b4500" },
  "assigned_user_ids": [
    { "$oid": "660a1f2b9f1d2c001a8b4567" } // Lecturers assigned to this node
  ],

  // 3. Dynamic Flexible Content (PDF inputs & metadata)
  "metadata": {
    "description": "Fundamentals of programming and logic.",
    "university_name": "Tech University", // Used if type == SCHOOL
    "original_file_url": "s3://bucket/uploads/lecture1.pptx", // Used if type == LECTURE
    "sequence_number": 1 // e.g. Lecture 1, Lecture 2
  },

  // 4. Uniform Parsed JSON Payload (All levels use the same output format)
  "parsed_data": {
    "summary": "Covers algorithm design, Big-O notation, and foundational data structures.",
    "learning_outcomes": [
      "Analyze runtime using Big-O",
      "Implement binary search"
    ],
    "topics": [
      {
        "topic_name": "Big-O Notation",
        "subtopics": ["Worst-case analysis", "Space complexity"],
        "bloom_level": "Analyze",
        "is_bloom_aligned": true,
        "alignment_notes": "Outcomes match the taxonomy applied."
      }
    ]
  },

  // 5. Output Artifacts
  "generated_pdf_url": "s3://bucket/reports/cs101_course_report.pdf",
  "created_at": "2026-03-31T11:00:00Z",
  "updated_at": "2026-03-31T11:00:00Z"
}

#JSON output

1. course_lecture schema : schema/course_lecture.schema.json
1. course_summary schema : schema/course_summary.schema.json
1. school_summary schema : schema/school_summary.schema.json


#Instructions

Build the app, use the database specifications but do not create the database yet. 