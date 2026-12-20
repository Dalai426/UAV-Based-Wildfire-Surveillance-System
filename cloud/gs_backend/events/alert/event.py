import sys
import json
from pathlib import Path

file_path = Path(sys.argv[1])

body = json.loads(file_path.read_text())

event = {
    "httpMethod": "POST",
    "path": "/ground-station/alert",
    "headers": {"Content-Type": "application/json"},
    "body": json.dumps(body),
    "isBase64Encoded": False,
}

print(json.dumps(event))
