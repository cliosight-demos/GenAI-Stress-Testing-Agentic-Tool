"""Git clean filter: keep demo sources, not locally generated results."""

import json
import sys


def clean(doc):
    if doc.get("nbformat") != 4:
        raise ValueError("Only Jupyter v4 demo notebooks can be staged.")
    doc["metadata"] = {key: doc["metadata"][key] for key in ("kernelspec", "language_info")
                       if key in doc["metadata"]}
    for cell in doc["cells"]:
        if cell.get("attachments"):
            raise ValueError("Remove notebook attachments before staging.")
        cell["metadata"] = {}
        if cell["cell_type"] == "code":
            cell.update(outputs=[], execution_count=None)
    return doc


if __name__ == "__main__":
    json.dump(clean(json.load(sys.stdin.buffer)), sys.stdout, indent=1, ensure_ascii=False,
              allow_nan=False)
    print()
