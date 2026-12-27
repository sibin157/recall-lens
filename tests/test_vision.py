import io
import tempfile
import unittest
from pathlib import Path

from server import create_app
from recall.vision import ScanError, interpret
from recall.models import Case


SAMPLES = Path(__file__).resolve().parents[1] / "examples"


class VisionTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.client = create_app(Path(folder.name) / "cases.db").test_client()
        self.case = Case.model_validate_json((SAMPLES / "ambiguous-dispatch.json").read_text())
        self.created = self.client.post("/api/cases", json=self.case.model_dump()).json
        self.url = "/api/cases/" + self.created["id"]

    def scan(self, name, record="mixer", rev=0):
        image = (SAMPLES / "records" / (name + ".jpg")).read_bytes()
        return self.client.post(self.url + "/scan", data={
            "revision": str(rev), "record": record, "image": (io.BytesIO(image), "factory.jpg")
        })

    def test_ambiguous_and_low_confidence_readings_are_blocked(self):
        lines = [{"text": value, "score": 0.99} for value in ["MIXER LOG", "LOT: S17", "RUN: R1"]]
        with self.assertRaises(ScanError):
            interpret(self.case, "mixer", lines + [{"text": "RUN: R3", "score": 0.99}])
        lines[1]["score"] = 0.7
        with self.assertRaises(ScanError):
            interpret(self.case, "mixer", lines)

    def test_invalid_photo(self):
        response = self.client.post(self.url + "/scan", data={
            "revision": "0", "record": "mixer", "image": (io.BytesIO(b"broken"), "photo.jpg")
        })
        self.assertEqual(response.status_code, 422)

    def test_general_paperwork_reads_pixels(self):
        image = (SAMPLES / "records" / "mixer.jpg").read_bytes()
        response = self.client.post(self.url + "/paperwork", data={"file": (io.BytesIO(image), "sheet.jpg")})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["suggested_values"], ["R1"])
        self.assertTrue(response.json["lot_matches_case"])
        self.assertEqual(self.client.get(self.url).json, self.created)

    def test_real_model_reads_and_binds_evidence(self):
        self.assertEqual(self.scan("other").status_code, 409)
        scan = self.scan("mixer").json
        self.assertEqual(scan["values"], ["R1"])
        self.assertEqual(scan["preview"]["packets_in_scope"], 5000)
        self.assertEqual(self.client.get(self.url).json, self.created)
        payload = {"record": "mixer", "revision": 0, "values": ["R3"], "receipt": scan["receipt"]}
        self.assertEqual(self.client.post(self.url + "/evidence", json=payload).status_code, 409)
        payload["values"] = ["R1"]
        response = self.client.post(self.url + "/evidence", json=payload)
        self.assertEqual(response.json["events"][0]["source"]["sha256"], scan["sha256"])
        self.assertEqual(response.json["result"]["ranking"][0]["record"], "dispatch:D1")
        dispatch = self.scan("D1", "dispatch:D1", 1).json
        self.assertEqual(dispatch["values"], ["R2"])
        self.assertEqual(dispatch["preview"]["distribution"][0]["destination"], "Chennai")
        self.assertEqual(dispatch["preview"]["packets_in_scope"], 2500)
        self.assertEqual(self.scan("D3", "dispatch:D1", 1).status_code, 409)
