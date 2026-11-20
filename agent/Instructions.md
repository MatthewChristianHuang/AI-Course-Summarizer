#Use Cases

1) As a lecturer, I want to be able to get a summary of my lecture slide, so I can determine whether my slides are aligned with the lecture's learning goals.

A lecturer should be able to:
1. Enter the app
2. Upload the lecture slides (pptx, word, txt, pdf, etc.)
3. See lecture learning outcomes
4. If no learning outcomes, the system should generate at least one learning outcome (explicitly stated to be generated) and present it as an option that can be picked. The lecturer can either pick one or more of these outcomes, or input lecture outcomes manually. This happens after the user clicks generate lecture summary
4. Receive a pdf output with uniform structure, containing course code, course name, course summary, lecture number, lecture summary, learning outcomes, topics, subtopics and bloom levels(based on learning outcomes only)
5. See the status and timer of the generation
6. View it again even if the lecturer exits the app

2) As a lecturer, I want to be able to get an aggregation of my course slides, so that I can see the summary of my course.

A lecturer should be able to:
1. Create an area where all lecture slides of the same course can be put together
2. Upload lecture slides in this area and read their individual generated pdfs
3. Move a previously uploaded lecture slide not in the area into the area, along with its information
4. When all lecture slides are uploaded and generated pdfs, be able to get an aggregation of the pdfs into one similarly structured pdf containing, course code, course name, course summary, aggregated learning outcomes (top 10-15), all topics and subtopics and amount of slides with each bloom level in percentage form.
5. Save the area and outputs
6. Make multiple areas for multiple courses the lecturer handles

3) As an university administrator, I want to be able to get an aggregation of a single school's courses, so I can get a summary of the school's goals and learning outcomes.

A university administrator should be able to:
1. Create an area where all courses belonging to a school can be put in
2. Put in courses into the area
3. Generate a pdf containing, univeristy name, school name, date created, aggregated learning outcomes from each course's individual summary (top 10-15), and amount of slides with each bloom level (highest percentage in each course) in percentage form.
4. Create a new course and put it into the school's area
5. Assign the new course to a lecturer, so that they can upload their lecture slides.
6. Regenerate the pdf output whenever
7. View individual courses without editing them

4) As an university administrator, I want to be able to get an aggregation of a single programmes's courses, so I can get a summary of the programme's goals and learning outcomes.

A university administrator should be able to:
1. Create an area where all courses belonging to a programme can be put in
2. A course can be put in both a school and programme
3. A programme can have multiple courses and courses can be from different schools
4. Once all courses are put in, Generate a pdf containing, univerisity name, programme name, date created, aggregated learning outcomes from each course's individual summary (top 10-15), and amount of slides with each bloom level (highest percentage in each course) in percentage form.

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

Build the app with local storage for now
Update the README when appropriate (for example, after a major feature is added)
Update the changelog, just before merging a branch


