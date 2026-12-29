import importlib.util
from pathlib import Path
import unittest


path = Path(__file__).resolve().with_name("validate-operator-upgrade.py")
spec = importlib.util.spec_from_file_location("upgrade_result_validator", path)
validator = importlib.util.module_from_spec(spec)
spec.loader.exec_module(validator)


class DiagnosisResultTest(unittest.TestCase):
    def test_valid_result(self):
        validator.validate({"classification": "needs_human", "summary": "Logs unavailable",
                            "evidence": ["Job log download failed"], "failure_signature": ""})

    def test_rejects_invalid_or_unexpected_fields(self):
        good = {"classification": "needs_human", "summary": "Missing logs",
                "evidence": ["log missing"], "failure_signature": ""}
        for update in ({"classification": "fix"}, {"summary": ""}, {"evidence": []},
                       {"unexpected": 1}, {"jira_status": "unavailable"}, {"related_jira": []}):
            result = dict(good)
            result.update(update)
            with self.subTest(update=update), self.assertRaises(ValueError):
                validator.validate(result)

    def test_fixable_result_requires_a_single_line_signature(self):
        good = {"classification": "test_bug", "summary": "Test failed",
                "evidence": ["log"], "failure_signature": "distinct failure message"}
        validator.validate(good)
        for signature in ("short", "two\nlines"):
            with self.subTest(signature=signature), self.assertRaises(ValueError):
                validator.validate(dict(good, failure_signature=signature))


if __name__ == "__main__":
    unittest.main()
