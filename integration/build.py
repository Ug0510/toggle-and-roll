"""Build a reproducible single-file installer from reviewed source files."""
import argparse
from pathlib import Path
import zipfile
from installer import source_payload


def build(output):
    entries = {"__main__.py": Path(__file__).with_name("installer.py").read_bytes()}
    entries.update({"bundle/" + key: value for key, value in source_payload()})
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "w") as archive:
        for name, content in sorted(entries.items()):
            info = zipfile.ZipInfo(name, (2000, 1, 1, 0, 0, 0))
            info.external_attr = 0o100644 << 16
            archive.writestr(info, content, compress_type=zipfile.ZIP_DEFLATED)
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    print(build(parser.parse_args().output))
