
from collections import defaultdict
from threading import Lock
from time import perf_counter

from flask import Flask, Response, g, request, jsonify, render_template
import csv
import io
import json
import os
import sqlite3

app = Flask(__name__, template_folder=".")

app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024
app.config["DATABASE"] = os.environ.get(
    "STUDENT_PORTAL_DATABASE",
    os.path.join(app.instance_path, "student_portal.sqlite3")
)

http_request_metrics = defaultdict(lambda: [0, 0.0])
http_request_metrics_lock = Lock()

STUDENT_FIELDS = {
    "name": {"label": "Student Name", "max_length": 100},
    "roll_no": {"label": "USN", "max_length": 30},
    "department": {"label": "Department", "max_length": 50},
    "semester": {"label": "Semester", "max_length": 20},
    "section": {"label": "Section", "max_length": 20},
    "course": {"label": "Course / Program", "max_length": 100},
    "email": {"label": "Email", "max_length": 254},
    "phone": {"label": "Phone", "max_length": 30},
    "date_of_birth": {"label": "Date of Birth", "max_length": 10},
    "gender": {"label": "Gender", "max_length": 40},
    "address": {"label": "Address", "max_length": 1000},
    "guardian_name": {"label": "Parent / Guardian Name", "max_length": 100},
    "guardian_phone": {"label": "Parent / Guardian Phone", "max_length": 30},
}

STUDENT_CSV_ALIASES = {
    "name": ("name", "studentname"),
    "roll_no": ("usn", "rollno", "rollnumber", "rollnousn"),
    "department": ("department", "dept"),
    "semester": ("semester", "sem"),
    "section": ("section",),
    "course": ("course", "program", "courseprogram"),
    "email": ("email", "studentemail"),
    "phone": ("phone", "mobile", "mobilenumber", "phonenumber"),
    "date_of_birth": ("dateofbirth", "dob", "birthdate"),
    "gender": ("gender",),
    "address": ("address",),
    "guardian_name": ("parentguardianname", "guardianname", "parentname"),
    "guardian_phone": (
        "parentguardianphone",
        "guardianphone",
        "parentphone",
    ),
}

os.makedirs(
    os.path.dirname(os.path.abspath(app.config["DATABASE"])),
    exist_ok=True
)

MODULES = {
    "academics": {
        "fields": {"course": "Course", "semester": "Semester", "instructor": "Instructor", "status": "Status"},
        "required": ["course"]
    },
    "departments": {
        "fields": {"name": "Department", "head": "Department Head", "program": "Program"},
        "required": ["name"]
    },
    "exams": {
        "fields": {"exam": "Exam", "course": "Course", "date": "Date", "student_usn": "Student USN", "marks": "Marks / Result", "status": "Status"},
        "required": ["exam", "course"]
    },
    "attendance": {
        "fields": {"student_usn": "Student USN", "course": "Course", "date": "Date", "status": "Status"},
        "required": ["student_usn", "date"]
    },
    "hostel": {
        "fields": {"student_usn": "Student USN", "hostel": "Hostel", "room": "Room", "status": "Status"},
        "required": ["student_usn", "hostel"]
    },
    "sports": {
        "fields": {"student_usn": "Student USN", "activity": "Activity", "date": "Date", "status": "Status"},
        "required": ["activity"]
    },
    "staff_users": {
        "fields": {"name": "Name", "role": "Role", "department": "Department", "email": "Email", "status": "Status"},
        "required": ["name", "role"]
    },
    "admissions": {
        "fields": {"applicant": "Applicant", "email": "Email", "program": "Program", "message": "Query", "status": "Status"},
        "required": ["applicant", "message"]
    },
    "accounting": {
        "fields": {"student_usn": "Student USN", "item": "Fee / Item", "amount": "Amount", "due_date": "Due Date", "status": "Status"},
        "required": ["item", "amount"]
    },
    "sms": {
        "fields": {"recipient": "Recipient", "message": "Message", "status": "Status"},
        "required": ["recipient", "message"]
    },
    "settings": {
        "fields": {"key": "Setting", "value": "Value"},
        "required": ["key", "value"]
    }
}

MODULE_DEFAULTS = {
    "academics": {"status": "Active"},
    "exams": {"status": "Booked"},
    "attendance": {"status": "Present"},
    "hostel": {"status": "Requested"},
    "sports": {"status": "Registered"},
    "staff_users": {"status": "Active"},
    "admissions": {"status": "New"},
    "accounting": {"status": "Pending"},
    "sms": {"status": "Simulated"}
}


def connect_database():
    connection = sqlite3.connect(app.config["DATABASE"])
    connection.row_factory = sqlite3.Row
    return connection


def initialize_database():
    connection = connect_database()
    try:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS students (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                roll_no TEXT NOT NULL COLLATE NOCASE UNIQUE,
                department TEXT NOT NULL,
                semester TEXT NOT NULL DEFAULT '',
                section TEXT NOT NULL DEFAULT '',
                course TEXT NOT NULL DEFAULT '',
                email TEXT NOT NULL DEFAULT '',
                phone TEXT NOT NULL DEFAULT '',
                date_of_birth TEXT NOT NULL DEFAULT '',
                gender TEXT NOT NULL DEFAULT '',
                address TEXT NOT NULL DEFAULT '',
                guardian_name TEXT NOT NULL DEFAULT '',
                guardian_phone TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS module_records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                module TEXT NOT NULL,
                payload TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE INDEX IF NOT EXISTS module_records_module_id
                ON module_records (module, id DESC);
            """
        )
        existing_columns = {
            row["name"]
            for row in connection.execute("PRAGMA table_info(students)")
        }
        for field in STUDENT_FIELDS:
            if field not in existing_columns:
                connection.execute(
                    f"ALTER TABLE students ADD COLUMN {field} "
                    "TEXT NOT NULL DEFAULT ''"
                )
        connection.commit()
    finally:
        connection.close()


def normalize_student_data(data):
    if not isinstance(data, dict):
        return None, "Invalid student data"

    values = {}
    for field, details in STUDENT_FIELDS.items():
        value = data.get(field, "")
        if value is None:
            value = ""
        elif isinstance(value, bool) or not isinstance(value, (str, int, float)):
            return None, f"{details['label']} must be text"
        value = str(value).strip()
        if len(value) > details["max_length"]:
            return None, f"{details['label']} exceeds the maximum length"
        values[field] = value

    for field in ("name", "roll_no", "department"):
        if not values[field]:
            return None, f"{STUDENT_FIELDS[field]['label']} is required"

    return values, None


def sort_students():
    connection = connect_database()
    try:
        rows = connection.execute(
            "SELECT * FROM students "
            "ORDER BY roll_no COLLATE NOCASE"
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        connection.close()


def validate_module_data(module, data):
    if not isinstance(data, dict):
        return None, "A JSON object is required"

    fields = MODULES[module]["fields"]
    unknown_fields = set(data) - set(fields)
    if unknown_fields:
        return None, "Unknown fields: " + ", ".join(sorted(unknown_fields))

    values = MODULE_DEFAULTS.get(module, {}).copy()
    for field in fields:
        if field in data:
            value = data[field]
            if not isinstance(value, (str, int, float)):
                return None, f"{fields[field]} must be text"
            value = str(value).strip()
            if len(value) > 1000:
                return None, f"{fields[field]} is too long"
            values[field] = value
        else:
            values.setdefault(field, "")

    for field in MODULES[module]["required"]:
        if not values[field]:
            return None, f"{fields[field]} is required"

    if module == "sms":
        values["status"] = "Simulated"

    return values, None


def module_record(row):
    return {
        "id": row["id"],
        **json.loads(row["payload"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"]
    }


initialize_database()


def escape_metric_label(value):
    return str(value).replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


@app.before_request
def start_request_timer():
    g.request_started_at = perf_counter()


@app.after_request
def record_request_metrics(response):
    if request.path != "/metrics":
        started_at = getattr(g, "request_started_at", None)
        if started_at is not None:
            route = request.url_rule.rule if request.url_rule else "unmatched"
            key = (request.method, route, str(response.status_code))
            with http_request_metrics_lock:
                http_request_metrics[key][0] += 1
                http_request_metrics[key][1] += perf_counter() - started_at
    return response


@app.route("/")
def home():
    return render_template("index.html")


@app.route("/health")
def health():
    return jsonify({"status": "ok"})


@app.route("/metrics")
def metrics():
    with http_request_metrics_lock:
        snapshot = {
            key: values.copy()
            for key, values in http_request_metrics.items()
        }

    lines = [
        "# HELP student_portal_up Whether the student portal is responding.",
        "# TYPE student_portal_up gauge",
        "student_portal_up 1",
        "# HELP student_portal_http_requests_total Total HTTP requests.",
        "# TYPE student_portal_http_requests_total counter",
        "# HELP student_portal_http_request_duration_seconds Request duration sum and count.",
        "# TYPE student_portal_http_request_duration_seconds summary",
    ]
    for (method, route, status), (count, duration_sum) in sorted(snapshot.items()):
        labels = (
            f'method="{escape_metric_label(method)}",'
            f'route="{escape_metric_label(route)}",'
            f'status="{escape_metric_label(status)}"'
        )
        lines.append(
            f"student_portal_http_requests_total{{{labels}}} {count}"
        )
        lines.append(
            "student_portal_http_request_duration_seconds_sum"
            f"{{{labels}}} {duration_sum}"
        )
        lines.append(
            "student_portal_http_request_duration_seconds_count"
            f"{{{labels}}} {count}"
        )

    return Response(
        "\n".join(lines) + "\n",
        mimetype="text/plain; version=0.0.4; charset=utf-8"
    )


# Display all students
@app.route("/students", methods=["GET"])
def get_students():
    return jsonify(sort_students())


# Manually add a student
@app.route("/students", methods=["POST"])
def add_student():
    data = request.get_json(silent=True)
    student, error = normalize_student_data(data)
    if error:
        return jsonify({"error": error}), 400

    connection = connect_database()
    try:
        columns = ", ".join(STUDENT_FIELDS)
        placeholders = ", ".join(f":{field}" for field in STUDENT_FIELDS)
        cursor = connection.execute(
            f"INSERT INTO students ({columns}) VALUES ({placeholders})",
            student
        )
        connection.commit()
        student_id = cursor.lastrowid
    except sqlite3.IntegrityError:
        connection.rollback()
        return jsonify({"error": "USN already exists"}), 409
    finally:
        connection.close()

    return jsonify({
        "message": "Student added successfully",
        "id": student_id
    }), 201


@app.route("/students/<int:index>", methods=["PUT"])
def update_student(index):
    sorted_records = sort_students()
    if not 0 <= index < len(sorted_records):
        return jsonify({"error": "Student not found"}), 404

    data = request.get_json(silent=True)
    student, error = normalize_student_data(data)
    if error:
        return jsonify({"error": error}), 400

    connection = connect_database()
    try:
        assignments = ", ".join(
            f"{field} = :{field}" for field in STUDENT_FIELDS
        )
        student["id"] = sorted_records[index]["id"]
        connection.execute(
            f"UPDATE students SET {assignments} WHERE id = :id",
            student
        )
        connection.commit()
    except sqlite3.IntegrityError:
        connection.rollback()
        return jsonify({"error": "USN already exists"}), 409
    finally:
        connection.close()

    return jsonify({"message": "Student updated successfully"})


# Import multiple students using CSV
@app.route("/students/import", methods=["POST"])
def import_students():

    if "file" not in request.files:
        return jsonify({
            "error": "Please select a CSV file"
        }), 400

    file = request.files["file"]

    if not file.filename:
        return jsonify({
            "error": "No file selected"
        }), 400

    if not file.filename.lower().endswith(".csv"):
        return jsonify({
            "error": "Only CSV files are allowed"
        }), 400

    try:
        content = file.read().decode("utf-8-sig")

        csv_stream = io.StringIO(content)

        while True:
            line_start = csv_stream.tell()
            line = csv_stream.readline()

            if not line:
                return jsonify({
                    "error": "CSV file is empty or has no header"
                }), 400

            if line.strip():
                csv_stream.seek(line_start)
                break

        reader = csv.DictReader(csv_stream)

        if not reader.fieldnames:
            return jsonify({
                "error": "CSV file is empty or has no header"
            }), 400

        # Normalize column headings so spaces, underscores, and punctuation match.
        headers = {
            "".join(
                character
                for character in header.strip().lower()
                if character.isalnum()
            ): header
            for header in reader.fieldnames
            if header
        }

        columns = {
            field: next(
                (headers[alias] for alias in aliases if alias in headers),
                None
            )
            for field, aliases in STUDENT_CSV_ALIASES.items()
        }

        if not columns["name"] or not columns["roll_no"]:
            return jsonify({
                "error": (
                    "Required columns: name and USN/roll number. "
                    "Department is optional and defaults to CSE."
                )
            }), 400

        imported = 0
        skipped = 0
        errors = []

        # Existing USNs
        existing_usns = {
            student["roll_no"].upper()
            for student in sort_students()
        }

        # Track USNs in current CSV
        csv_usns = set()
        new_records = []

        for row_number, row in enumerate(reader, start=2):

            if row_number > 1001:
                errors.append(
                    "Maximum import limit is 1000 student records."
                )
                break

            # Handle malformed CSV rows
            if None in row:
                skipped += 1
                errors.append(
                    f"Row {row_number}: Extra columns found."
                )
                continue

            record = {
                field: (row.get(column) or "").strip() if column else ""
                for field, column in columns.items()
            }

            if not any(record.values()):
                continue

            if not columns["department"]:
                record["department"] = "CSE"

            student, validation_error = normalize_student_data(record)
            if validation_error:
                skipped += 1
                errors.append(f"Row {row_number}: {validation_error}.")
                continue

            normalized_usn = student["roll_no"].upper()

            if normalized_usn in existing_usns:
                skipped += 1
                errors.append(
                    f"Row {row_number}: USN {student['roll_no']} already exists."
                )
                continue

            if normalized_usn in csv_usns:
                skipped += 1
                errors.append(
                    f"Row {row_number}: Duplicate USN {student['roll_no']} in CSV."
                )
                continue

            new_records.append(student)

            csv_usns.add(normalized_usn)
            existing_usns.add(normalized_usn)

            imported += 1

        if new_records:
            connection = connect_database()
            try:
                columns_sql = ", ".join(STUDENT_FIELDS)
                placeholders = ", ".join(
                    f":{field}" for field in STUDENT_FIELDS
                )
                connection.executemany(
                    f"INSERT INTO students ({columns_sql}) "
                    f"VALUES ({placeholders})",
                    new_records
                )
                connection.commit()
            except sqlite3.IntegrityError:
                connection.rollback()
                return jsonify({
                    "error": "A student USN already exists."
                }), 409
            finally:
                connection.close()

        return jsonify({
            "message": "CSV import completed",
            "imported": imported,
            "skipped": skipped,
            "total": len(sort_students()),
            "errors": errors
        }), 200

    except UnicodeDecodeError:
        return jsonify({
            "error": "Invalid file encoding. Please use UTF-8 CSV."
        }), 400

    except csv.Error:
        return jsonify({
            "error": "Unable to read CSV file."
        }), 400


# Delete a student
@app.route("/students/<int:index>", methods=["DELETE"])
def delete_student(index):

    sorted_students = sort_students()

    if not 0 <= index < len(sorted_students):
        return jsonify({"error": "Student not found"}), 404

    connection = connect_database()
    try:
        connection.execute(
            "DELETE FROM students WHERE id = ?",
            (sorted_students[index]["id"],)
        )
        connection.commit()
    finally:
        connection.close()

    return jsonify({"message": "Student deleted successfully"})


@app.route("/api/modules/<module>", methods=["GET", "POST"])
def module_collection(module):
    if module not in MODULES:
        return jsonify({"error": "Unknown module"}), 404

    if request.method == "GET":
        connection = connect_database()
        try:
            rows = connection.execute(
                "SELECT id, payload, created_at, updated_at "
                "FROM module_records WHERE module = ? ORDER BY id DESC",
                (module,)
            ).fetchall()
            return jsonify([module_record(row) for row in rows])
        finally:
            connection.close()

    values, error = validate_module_data(
        module,
        request.get_json(silent=True)
    )
    if error:
        return jsonify({"error": error}), 400

    connection = connect_database()
    try:
        cursor = connection.execute(
            "INSERT INTO module_records (module, payload) VALUES (?, ?)",
            (module, json.dumps(values, ensure_ascii=False))
        )
        connection.commit()
        row = connection.execute(
            "SELECT id, payload, created_at, updated_at "
            "FROM module_records WHERE id = ?",
            (cursor.lastrowid,)
        ).fetchone()
        return jsonify(module_record(row)), 201
    finally:
        connection.close()


@app.route("/api/modules/<module>/<int:record_id>", methods=["PUT", "DELETE"])
def module_record_item(module, record_id):
    if module not in MODULES:
        return jsonify({"error": "Unknown module"}), 404

    connection = connect_database()
    try:
        row = connection.execute(
            "SELECT id, payload, created_at, updated_at "
            "FROM module_records WHERE module = ? AND id = ?",
            (module, record_id)
        ).fetchone()

        if row is None:
            return jsonify({"error": "Record not found"}), 404

        if request.method == "DELETE":
            connection.execute(
                "DELETE FROM module_records WHERE module = ? AND id = ?",
                (module, record_id)
            )
            connection.commit()
            return jsonify({"message": "Record deleted"})

        values, error = validate_module_data(
            module,
            request.get_json(silent=True)
        )
        if error:
            return jsonify({"error": error}), 400

        connection.execute(
            "UPDATE module_records SET payload = ?, "
            "updated_at = CURRENT_TIMESTAMP WHERE module = ? AND id = ?",
            (json.dumps(values, ensure_ascii=False), module, record_id)
        )
        connection.commit()
        updated_row = connection.execute(
            "SELECT id, payload, created_at, updated_at "
            "FROM module_records WHERE module = ? AND id = ?",
            (module, record_id)
        ).fetchone()
        return jsonify(module_record(updated_row))
    finally:
        connection.close()


# File size error
@app.errorhandler(413)
def file_too_large(error):
    return jsonify({
        "error": "File too large. Maximum size is 2 MB."
    }), 413


if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=5000,
        debug=True
    )
