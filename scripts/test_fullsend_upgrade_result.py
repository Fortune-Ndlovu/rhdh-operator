import importlib.util
from pathlib import Path
import unittest


path = Path(__file__).resolve().parent.parent / ".fullsend/rhdh/scripts/validate-operator-upgrade.py"
spec = importlib.util.spec_from_file_location("upgrade_result_validator", path)
validator = importlib.util.module_from_spec(spec)
spec.loader.exec_module(validator)


class DiagnosisResultTest(unittest.TestCase):
    def test_valid_result(self):
        validator.validate({"classification": "needs_human", "summary": "Logs unavailable",
                            "evidence": ["Job log download failed"], "jira_status": "unavailable",
                            "failure_signature": "", "related_jira": []})

    def test_rejects_invalid_or_unexpected_fields(self):
        good = {"classification": "needs_human", "summary": "Missing logs",
                "evidence": ["log missing"], "jira_status": "unavailable", "failure_signature": "",
                "related_jira": []}
        for update in ({"classification": "fix"}, {"jira_status": "matched"},
                       {"summary": ""}, {"evidence": []}, {"unexpected": 1},
                       {"related_jira": ["PRIVATE-123"]}, {"related_jira": [{}]}):
            result = dict(good)
            result.update(update)
            with self.subTest(update=update), self.assertRaises(ValueError):
                validator.validate(result)

    def test_fixable_result_requires_a_single_line_signature(self):
        good = {"classification": "test_bug", "summary": "Test failed",
                "evidence": ["log"], "jira_status": "unavailable",
                "failure_signature": "distinct failure message", "related_jira": []}
        validator.validate(good)
        for signature in ("short", "two\nlines"):
            with self.subTest(signature=signature), self.assertRaises(ValueError):
                validator.validate(dict(good, failure_signature=signature))


if __name__ == "__main__":
    unittest.main()
