import io
import os
import sys
import zipfile
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app


@pytest.fixture
def client(tmp_path):
    app = create_app(
        {
            "TESTING": True,
            "MOMC_DB_MODE": "sqlite",
            "MOMC_SQLITE_DIR": str(tmp_path),
            "MOMC_MASTER_DB": "momc_test_master",
        }
    )
    with app.test_client() as c:
        yield c


def login(client, username="admin", password="momc2026"):
    return client.post("/api/auth/login", json={"username": username, "password": password})


def test_full_momc_pipeline_and_mno_qualifiers(client):
    # 1. Unauthenticated requests blocked
    res = client.get("/api/bootstrap")
    assert res.status_code == 401

    # 2. Login with shared admin credentials
    res = login(client)
    assert res.status_code == 200
    data = res.get_json()
    assert data["authenticated"] is True
    assert data["current_year"] == "2026-2027"

    # 3. Create Exam Centers (Center_registration)
    for code, name in [
        ("CTR-YGN", "Yangon Central High School"),
        ("CTR-MDY", "Mandalay No.1 High School"),
        ("CTR-FINAL", "National Olympiad Hall"),
    ]:
        r = client.post(
            "/api/centers",
            json={"center_code": code, "center_name": name, "notes": f"Notes for {code}"},
        )
        assert r.status_code == 201

    # 4. Register Students across JUNIOR, SENIOR1, SENIOR2, TST
    students = [
        ("S1-001", "Aung Kyaw", "SENIOR1", "CTR-YGN", "12/YGN(N)001", "2009-05-10"),
        ("S1-002", "Su Myat", "SENIOR1", "CTR-MDY", "09/MDY(N)002", "2009-08-14"),
        ("S2-001", "Min Thu", "SENIOR2", "CTR-YGN", "12/YGN(N)003", "2008-02-20"),
        ("S2-002", "Hnin Wai", "SENIOR2", "CTR-MDY", "09/MDY(N)004", "2008-11-03"),
        ("J-001", "Ko Ko", "JUNIOR", "CTR-YGN", "12/YGN(N)005", "2011-04-12"),
        ("TST-001", "Thura Lin", "TST", "CTR-YGN", "12/YGN(N)006", "2008-01-01"),
    ]
    for scode, sname, cat, ctr, idc, dob in students:
        r = client.post(
            "/api/students",
            json={
                "student_code": scode,
                "student_name": sname,
                "category_code": cat,
                "registered_center_code": ctr,
                "id_card": idc,
                "dob": dob,
            },
        )
        assert r.status_code == 201

    # 5. Create Exams: S1-R1, S2-R1, S1-R2, S2-R2, MNO (Senior1+Senior2), TST-MOCK (2-Day)
    assert client.post(
        "/api/exams",
        json={
            "exam_code": "S1-R1",
            "exam_name": "Senior 1 Round 1",
            "categories": ["SENIOR1"],
            "qualifiers": [],
            "exam_date": "2026-10-01",
            "max_mark": 100,
            "cutoff_mark": 60,
        },
    ).status_code == 201

    assert client.post(
        "/api/exams",
        json={
            "exam_code": "S2-R1",
            "exam_name": "Senior 2 Round 1",
            "categories": ["SENIOR2"],
            "qualifiers": [],
            "exam_date": "2026-10-01",
            "max_mark": 100,
            "cutoff_mark": 60,
        },
    ).status_code == 201

    assert client.post(
        "/api/exams",
        json={
            "exam_code": "S1-R2",
            "exam_name": "Senior 1 Round 2",
            "categories": ["SENIOR1"],
            "qualifiers": ["S1-R1"],
            "exam_date": "2026-11-01",
            "max_mark": 100,
            "cutoff_mark": 70,
        },
    ).status_code == 201

    assert client.post(
        "/api/exams",
        json={
            "exam_code": "S2-R2",
            "exam_name": "Senior 2 Round 2",
            "categories": ["SENIOR2"],
            "qualifiers": ["S2-R1"],
            "exam_date": "2026-11-01",
            "max_mark": 100,
            "cutoff_mark": 70,
        },
    ).status_code == 201

    # MNO draws from BOTH Senior 1 and Senior 2 and has qualifiers S1-R2 + S2-R2
    assert client.post(
        "/api/exams",
        json={
            "exam_code": "MNO",
            "exam_name": "Myanmar National Olympiad Final",
            "categories": ["SENIOR1", "SENIOR2"],
            "qualifiers": ["S1-R2", "S2-R2"],
            "exam_date": "2026-12-01",
            "max_mark": 100,
            "cutoff_mark": 75,
        },
    ).status_code == 201

    # TST 2-day exam (with IMO mock on day 2, single combined total score)
    assert client.post(
        "/api/exams",
        json={
            "exam_code": "TST-2DAY",
            "exam_name": "TST + IMO Mock (2 Days)",
            "categories": ["TST"],
            "qualifiers": [],
            "exam_date": "2026-12-10",
            "exam_end_date": "2026-12-11",
            "max_mark": 84,
            "cutoff_mark": 42,
        },
    ).status_code == 201

    # 6. Round 1 Selection & Scores for S1-R1
    sel_s1_r1 = client.get("/api/exams/S1-R1/selection").get_json()
    eligible_codes = {s["student_code"] for s in sel_s1_r1["eligible"]}
    assert eligible_codes == {"S1-001", "S1-002"}

    # Register both Senior 1 students for S1-R1
    r = client.post(
        "/api/exams/S1-R1/registrations",
        json={
            "items": [
                {"student_code": "S1-001", "sitting_center_code": "CTR-YGN"},
                {"student_code": "S1-002", "sitting_center_code": "CTR-MDY"},
            ]
        },
    )
    assert r.status_code == 201

    # Enter only 1 score first -> confirmation should be blocked until all scores entered
    client.post("/api/exams/S1-R1/results", json={"student_code": "S1-001", "score": 80})
    confirm_early = client.post("/api/exams/S1-R1/confirm", json={"pass_operator": ">=", "cutoff_mark": 60})
    assert confirm_early.status_code == 400
    assert "do not have scores entered" in confirm_early.get_json()["error"]

    # Enter 2nd score (exactly 60) -> now all scores entered!
    client.post("/api/exams/S1-R1/results", json={"student_code": "S1-002", "score": 60})

    # Teacher chooses '>' (strictly greater than 60) -> S1-001 (80) passes, S1-002 (60) fails!
    confirm_res = client.post("/api/exams/S1-R1/confirm", json={"pass_operator": ">", "cutoff_mark": 60})
    assert confirm_res.status_code == 200
    c_json = confirm_res.get_json()
    assert c_json["pass_count"] == 1
    assert c_json["fail_count"] == 1
    assert c_json["is_locked"] is True

    # Locked exam blocks score modifications unless unlocked
    locked_edit = client.post("/api/exams/S1-R1/results", json={"student_code": "S1-002", "score": 90})
    assert locked_edit.status_code == 400

    # 7. Check S1-R2 Selection: only S1-001 made the S1-R1 cutoff; S1-002 is in override_candidates
    sel_s1_r2 = client.get("/api/exams/S1-R2/selection").get_json()
    assert [s["student_code"] for s in sel_s1_r2["eligible"]] == ["S1-001"]
    assert "S1-002" in [s["student_code"] for s in sel_s1_r2["override_candidates"]]

    # Select S1-001 as qualified and S1-002 as manual override for S1-R2
    assert client.post(
        "/api/exams/S1-R2/registrations",
        json={"student_code": "S1-001", "sitting_center_code": "CTR-FINAL", "allow_override": False},
    ).status_code == 201
    assert client.post(
        "/api/exams/S1-R2/registrations",
        json={"student_code": "S1-002", "sitting_center_code": "CTR-FINAL", "allow_override": True},
    ).status_code == 201

    # Enter S1-R2 scores & confirm with '>=' 70 (S1-001 scores 85 -> PASS, S1-002 scores 50 -> FAIL)
    client.post(
        "/api/exams/S1-R2/results",
        json={
            "items": [
                {"student_code": "S1-001", "score": 85},
                {"student_code": "S1-002", "score": 50},
            ]
        },
    )
    assert client.post("/api/exams/S1-R2/confirm", json={"pass_operator": ">=", "cutoff_mark": 70}).status_code == 200

    # 8. Run S2-R1 and S2-R2 so S2-001 passes into MNO
    client.post("/api/exams/S2-R1/registrations", json={"student_code": "S2-001", "sitting_center_code": "CTR-YGN"})
    client.post("/api/exams/S2-R1/results", json={"student_code": "S2-001", "score": 90})
    client.post("/api/exams/S2-R1/confirm", json={"pass_operator": ">=", "cutoff_mark": 60})

    client.post("/api/exams/S2-R2/registrations", json={"student_code": "S2-001", "sitting_center_code": "CTR-FINAL"})
    client.post("/api/exams/S2-R2/results", json={"student_code": "S2-001", "score": 88})
    client.post("/api/exams/S2-R2/confirm", json={"pass_operator": ">=", "cutoff_mark": 70})

    # 9. Check MNO Selection: should contain union of passers from S1-R2 (S1-001) and S2-R2 (S2-001)!
    sel_mno = client.get("/api/exams/MNO/selection").get_json()
    mno_eligible_codes = {s["student_code"] for s in sel_mno["eligible"]}
    assert mno_eligible_codes == {"S1-001", "S2-001"}

    # Register both for MNO at CTR-FINAL
    client.post(
        "/api/exams/MNO/registrations",
        json={
            "items": [
                {"student_code": "S1-001", "sitting_center_code": "CTR-FINAL"},
                {"student_code": "S2-001", "sitting_center_code": "CTR-FINAL"},
            ]
        },
    )
    client.post(
        "/api/exams/MNO/results",
        json={
            "items": [
                {"student_code": "S1-001", "score": 92},
                {"student_code": "S2-001", "score": 95},
            ]
        },
    )
    client.post("/api/exams/MNO/confirm", json={"pass_operator": ">=", "cutoff_mark": 75})

    # 10. Verify Tabulator View & Per-School CSV/ZIP Exports
    view_res = client.get("/api/views/table/exam_results?exam_code=MNO").get_json()
    assert len(view_res["rows"]) == 2
    assert view_res["rows"][0]["student_code"] == "S2-001"
    assert view_res["rows"][0]["rank"] == 1
    assert view_res["rows"][1]["student_code"] == "S1-001"
    assert view_res["rows"][1]["rank"] == 2

    csv_resp = client.get("/api/export/school-csv?exam_code=MNO&center_code=CTR-FINAL&mode=results")
    assert csv_resp.status_code == 200
    assert "S2-001" in csv_resp.get_data(as_text=True)

    zip_resp = client.get("/api/export/all-schools-zip?exam_code=MNO&mode=results")
    assert zip_resp.status_code == 200
    zf = zipfile.ZipFile(io.BytesIO(zip_resp.data))
    assert any("CTR-FINAL" in name for name in zf.namelist())

    # 11. Create New Year DB (2027-2028) cloning centers from 2026-2027
    new_yr = client.post(
        "/api/years",
        json={"label": "2027-2028", "clone_centers_from": "2026-2027"},
    )
    assert new_yr.status_code == 201
    boot_2027 = client.get("/api/bootstrap").get_json()
    assert boot_2027["year"]["label"] == "2027-2028"
    assert boot_2027["summary"]["centers"] == 3
    assert boot_2027["summary"]["students"] == 0

    # 12. Audit log recorded actions
    audit_2026 = client.get("/api/audit?year=2026-2027").get_json()
    actions = {a["action"] for a in audit_2026["audit_logs"]}
    assert "CONFIRM_PASS" in actions
    assert "OVERRIDE_SELECT" in actions
