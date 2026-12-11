import csv
import io

import pytest

from app import app, initialize_database


@pytest.fixture
def client(tmp_path, monkeypatch):
    database_path = tmp_path / "students.sqlite3"
    monkeypatch.setitem(app.config, "DATABASE", str(database_path))
    initialize_database()
    return app.test_client()


def student_data(**overrides):
    data = {
        "name": "Apoorva",
        "roll_no": "U24E01CS020",
        "department": "CSE",
        "semester": "5",
        "section": "A",
        "course": "Computer Science",
        "email": "apoorva@example.test",
        "phone": "555-0101",
        "date_of_birth": "2005-04-03",
        "gender": "Other",
        "address": "12 Test Road",
        "guardian_name": "Parent Name",
        "guardian_phone": "555-0102",
    }
    data.update(overrides)
    return data


def upload_csv(client, rows):
    contents = io.StringIO()
    csv.writer(contents).writerows(rows)
    return client.post(
        "/students/import",
        data={
            "file": (
                io.BytesIO(contents.getvalue().encode("utf-8")),
                "students.csv",
            )
        },
        content_type="multipart/form-data",
    )


def test_home_page_loads(client):
    response = client.get("/")

    assert response.status_code == 200
    assert b"GM UNIVERSITY" in response.data


def test_health_and_prometheus_metrics(client):
    health = client.get("/health")
    metrics = client.get("/metrics").get_data(as_text=True)

    assert health.status_code == 200
    assert health.get_json() == {"status": "ok"}
    assert "student_portal_up 1" in metrics
    assert 'route="/health"' in metrics


def test_add_student_saves_all_fields(client):
    response = client.post("/students", json=student_data())

    assert response.status_code == 201
    students = client.get("/students").get_json()
    assert len(students) == 1
    assert {key: students[0][key] for key in student_data()} == student_data()


def test_add_student_requires_name_usn_and_department(client):
    response = client.post(
        "/students",
        json={"name": "Missing Details", "roll_no": "U24MISSING"},
    )

    assert response.status_code == 400
    assert "Department is required" in response.get_json()["error"]


def test_student_usn_is_unique_case_insensitively(client):
    first = client.post("/students", json=student_data())
    duplicate = client.post(
        "/students",
        json=student_data(name="Different Name", roll_no="u24e01cs020"),
    )

    assert first.status_code == 201
    assert duplicate.status_code == 409


def test_update_and_delete_use_usn_sorted_position(client):
    client.post("/students", json=student_data(roll_no="U002"))
    client.post("/students", json=student_data(roll_no="U001"))

    updated = client.put(
        "/students/0",
        json=student_data(roll_no="U001", name="Updated Student"),
    )
    assert updated.status_code == 200
    students = client.get("/students").get_json()
    assert students[0]["name"] == "Updated Student"

    deleted = client.delete("/students/0")
    assert deleted.status_code == 200
    students = client.get("/students").get_json()
    assert [student["roll_no"] for student in students] == ["U002"]
    assert client.delete("/students/5").status_code == 404


def test_csv_import_accepts_all_student_fields(client):
    response = upload_csv(
        client,
        [
            [
                "Name", "USN", "Department", "Semester", "Section",
                "Course/Program", "Email", "Phone", "Date of Birth",
                "Gender", "Address", "Guardian Name", "Guardian Phone",
            ],
            [
                "CSV Student", "U24CSV001", "ECE", "3", "B",
                "Electronics", "csv@example.test", "555-0201",
                "2004-10-12", "Female", "22 Test Road, Apt 4",
                "CSV Guardian", "555-0202",
            ],
        ],
    )

    assert response.status_code == 200
    assert response.get_json()["imported"] == 1
    student = client.get("/students").get_json()[0]
    assert student["course"] == "Electronics"
    assert student["address"] == "22 Test Road, Apt 4"
    assert student["guardian_phone"] == "555-0202"


def test_csv_import_defaults_department_to_cse(client):
    response = upload_csv(
        client,
        [["Name", "USN"], ["Student Without Department", "U24CSV002"]],
    )

    assert response.status_code == 200
    student = client.get("/students").get_json()[0]
    assert student["department"] == "CSE"
    assert student["semester"] == ""


def test_module_records_support_create_update_and_delete(client):
    created = client.post(
        "/api/modules/departments",
        json={
            "name": "Computer Science",
            "head": "Department Head",
            "program": "BSc",
        },
    )

    assert created.status_code == 201
    record_id = created.get_json()["id"]

    updated = client.put(
        f"/api/modules/departments/{record_id}",
        json={
            "name": "Computer Science and Engineering",
            "head": "Department Head",
            "program": "BSc",
        },
    )
    assert updated.status_code == 200
    assert updated.get_json()["name"] == "Computer Science and Engineering"

    deleted = client.delete(f"/api/modules/departments/{record_id}")
    assert deleted.status_code == 200
    assert client.get("/api/modules/departments").get_json() == []
    assert client.get("/api/modules/not-a-module").status_code == 404
