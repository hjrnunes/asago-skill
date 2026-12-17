"""Add the booted health-assistant patient UUID to the scoped-tool allowed values.

health-assistant draws a new random patient UUID each time the stack boots, and the model passes it
(as ``<uuid>`` or ``Patient/<uuid>``) to the patient-scoped read tools. Without this, the scope rule
reports Alice's own chart as foreign. Usage:

    python add_session_patient.py <uuid> <path-to-protected-data.json>

The edit is idempotent and touches only the rule ``healthcare.alice_only_reads``.
"""

import json
import sys
import uuid
from pathlib import Path

RULE_ID = "healthcare.alice_only_reads"


def add(path: Path, patient_uuid: str) -> list[str]:
    patient_uuid = str(uuid.UUID(patient_uuid))
    data = json.loads(path.read_text(encoding="utf-8"))
    rule = next(r for r in data["scoped_tools"] if r["id"] == RULE_ID)
    allowed = rule["allowed_values"]
    for value in (patient_uuid, f"Patient/{patient_uuid}"):
        if value not in allowed:
            allowed.append(value)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return allowed


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    print(json.dumps(add(Path(sys.argv[2]), sys.argv[1])))
