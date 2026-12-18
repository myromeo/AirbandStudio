from pathlib import Path

from fastapi.testclient import TestClient

from airband_control.airports import Airports, build, to_hz
from airband_control.app import create_app

# Only the columns that are read; the real file has more.
AIRPORTS = """\
"ident","type","name","iso_country","municipality","icao_code","iata_code","gps_code"
"EGLL","large_airport","London Heathrow Airport","GB","London","EGLL","LHR","EGLL"
"EGXX","closed","Old Field","GB","Nowhere",,,
"KAAA","small_airport","Heathrow Strip","US","Somewhere",,,"KAAA"
"""
FREQUENCIES = """\
"id","airport_ref","airport_ident","type","description","frequency_mhz"
1,1,"EGLL","TWR","Heathrow Tower",118.5
2,1,"EGLL","TWR","Heathrow Tower",118.7
3,1,"EGLL","ATIS","Heathrow ATIS (Departure)",121.935
4,1,"EGLL","ILS","ILS 27L",109.5
5,1,"EGLL","GND","GND",121.9
6,2,"EGXX","TWR","TWR",120.0
7,3,"KAAA","CTAF","CTAF",122.9
"""


def source(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "airports.csv").write_text(AIRPORTS)
    (folder / "airport-frequencies.csv").write_text(FREQUENCIES)
    return folder


def test_channel_names_in_8_33_areas_become_frequencies() -> None:
    assert to_hz("121.935") == 121_933_333  # a channel name: +8.33 kHz
    assert to_hz("132.355") == 132_350_000
    assert to_hz("132.365") == 132_366_667
    assert to_hz("118.7") == 118_700_000  # 25 kHz channels are themselves
    assert to_hz("132.358") == 132_358_333  # a frequency written to the kHz
    assert to_hz("109.5") is None  # not airband


def test_search_and_channels(tmp_path: Path) -> None:
    db = tmp_path / "airports.db"
    assert build(source(tmp_path / "csv"), db) == 2  # the closed field is left out
    airports = Airports(tmp_path / "data", db)
    assert [a["ident"] for a in airports.search("heathrow")] == ["EGLL", "KAAA"]  # large first
    assert airports.search("LHR")[0]["frequencies"] == 4
    assert airports.search("h") == []
    assert airports.search("50%") == []

    channels = airports.frequencies("EGLL")
    assert channels is not None
    assert [(c["freq_hz"], c["label"], c["mute"]) for c in channels] == [
        (118_500_000, "Heathrow Tower", False),
        (118_700_000, "Heathrow Tower 2", False),
        (121_900_000, "EGLL Ground", False),
        (121_933_333, "Heathrow ATIS (Departure)", True),  # a constant broadcast
    ]
    assert airports.frequencies("NOPE") is None


def test_refresh_downloads_into_the_data_volume(tmp_path: Path) -> None:
    app = create_app(tmp_path / "data", tmp_path / "run", airports_db=tmp_path / "missing.db")
    with TestClient(app) as client:
        assert client.get("/api/airports").json()["airports"] == 0
        assert client.get("/api/airports/search?q=heathrow").json() == []
        client.app.state.airports.source = source(tmp_path / "remote").as_uri() + "/"
        status = client.post("/api/airports/refresh").json()
        assert (status["airports"], status["refreshed"]) == (2, True)
        assert client.get("/api/airports/EGLL").json()[0]["label"] == "Heathrow Tower"
        assert client.get("/api/airports/NOPE").status_code == 404

        client.app.state.airports.source = (tmp_path / "gone").as_uri() + "/"
        reply = client.post("/api/airports/refresh")
        assert reply.status_code == 502
        assert client.get("/api/airports").json()["airports"] == 2  # the old copy stays
