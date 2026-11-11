Iteration 1

#Use Cases

1) As a lecturer, I want to be able to get a summary of my lecture slide, so I can determine whether my slides are aligned with the lecture's learning goals.

A lecturer should be able to:
1. Enter the app
2. Upload the lecture slides (pptx, word, txt, pdf, etc.)
3. See lecture learning outcomes
4. If no learning outcomes, the system should generate at least one learning outcome (explicitly stated to be generated) and present it as an option that can be picked. The lecturer can either pick one or more of these outcomes, or input lecture outcomes manually. This happens after the user clicks generate lecture summary
4. Receive a pdf output with uniform structure, containing course code, course name, course description, lecture number, lecture summary, learning outcomes, topics, subtopics, bloom levels and whether or not it is bloom aligned with the learning outcomes
5. See the status and timer of the generation
6. View it again even if the lecturer exits the app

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
4. Create a new course and put it into the school's area
5. Assign the new course to a lecturer, so that they can upload their lecture slides.
6. Regenerate the pdf output whenever
7. View individual courses without editing them


#Technical Stack

HTML (for now)
Python Flask
MongoDB

#Database Specification

School ->(one to many) Course ->(one to many) lectures

#JSON output

1. course_lecture schema : schema/course_lecture.schema.json
1. course_summary schema : schema/course_summary.schema.json
1. school_summary schema : schema/school_summary.schema.json


#Instructions

Build the app, use the database specifications but do not create the database yet. 
-----------------------------------------------------------------------------------------------------------
Iteration 2

Bloom levels for each lecture can now be derived only from the learning outcomes of the lecture, without evaluation of the content or alignment. Learning outcomes can be identified directly from the slides/lecture material and generated (indicate if it is generated).

When creating a summary of the whole course, all the learning outcomes of the lectures inside a course must be condensed/summarised into 15-20 learning outcomes, the same applies to school level summaries. In order to do this, an LLM may have to be used. Each summary should also contain the number of each type of bloom in each group, preferably in percentage form.

For each run, update the readme appropriately as well as create a new changelog for each second point version (i.e. 0.1 to 0.2), the current version is 0.1 and current changes will be 0.1.1 until I decide to change the versions.

A new requirement is another data group, named programme. Programme works similarly to school, but this time the courses are specific to a certain programme. The courses included in the programme need not be in the same school and administrators can drag and drop individual courses into a programme, even if the course is already part of a school and does not change its status as belonging to a school.


