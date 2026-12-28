"""Bewacht die Schranke `pyarrow<27` in `pyproject.toml`.

pyarrow 27.0.0 weist JSON-Zeilen ab rund 1 MB zurueck («This parser can't
support a document that big»). `datasets` liest `rcds/swiss_legislation` ueber
genau diese Funktion, und seit dem 21.12.2026 scheiterte daran jeder Download.

Geprueft wird das Verhalten und nicht die Versionsnummer: Hebt ein
Dependabot-PR die Schranke an, sagt dieser Test, ob die neue Version die Zeilen
wieder liest. Ohne Netz, weil der Fehler im Parser liegt und nicht in der Quelle.
"""

import io
import json

import pyarrow.json as paj

# Deutlich ueber der gemessenen Grenze: 0,5 MB las 27.0.0 noch, 1 MB nicht mehr.
_ZEILE_BYTES = 4_000_000


def test_pyarrow_liest_mehrere_megabyte_in_einer_json_zeile():
    zeile = json.dumps({"html_content": "x" * _ZEILE_BYTES}).encode() + b"\n"

    tabelle = paj.read_json(
        io.BytesIO(zeile * 2),
        read_options=paj.ReadOptions(block_size=64 << 20),
    )

    assert tabelle.num_rows == 2
    assert len(tabelle["html_content"][0].as_py()) == _ZEILE_BYTES
