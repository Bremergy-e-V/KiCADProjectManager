import json

import pytest

from kicad_project_manager.config import CONFIG_FILE, Config, ConfigError, ConfigRepo, Order, Project


def sample() -> Config:
    c = Config(name="PCBs", default_owner="PCB_Engineering")
    c.add_folder((), "Customers")
    c.add_folder(("Customers",), "ACME")
    c.add_folder((), "Internal")
    c.add_project(("Customers", "ACME"), Project("Motor Controller", "PCB_Engineering/motor", id="m"))
    c.add_project((), Project("Test Jig", "PCB_Engineering/jig", id="j"))
    return c


def test_round_trip():
    c = sample()
    again = Config.from_dict(json.loads(json.dumps(c.to_dict())))
    assert again.to_dict() == c.to_dict()
    assert again.find_project("m") == (("Customers", "ACME"), again.folder(("Customers", "ACME")).projects[0])


def test_folder_names_validated():
    c = sample()
    for bad in ("", "  ", "a/b", "a\\b"):
        with pytest.raises(ConfigError):
            c.add_folder((), bad)
    with pytest.raises(ConfigError):
        c.add_folder((), "customers")  # case-insensitive duplicate


def test_move_folder():
    c = sample()
    assert c.move_folder(("Customers", "ACME"), ("Internal",)) == ("Internal", "ACME")
    assert c.find_project("m")[0] == ("Internal", "ACME")
    with pytest.raises(ConfigError):
        c.move_folder(("Internal",), ("Internal", "ACME"))  # into own child
    with pytest.raises(ConfigError):
        c.move_folder(("Internal",), ("Internal",))


def test_move_and_remove_project():
    c = sample()
    c.move_project("j", ("Internal",))
    assert c.find_project("j")[0] == ("Internal",)
    c.remove_project("j")
    with pytest.raises(ConfigError):
        c.find_project("j")


def test_delete_only_empty_folder():
    c = sample()
    with pytest.raises(ConfigError):
        c.delete_folder(("Customers",))
    c.delete_folder(("Internal",))
    assert not c.has_folder(("Internal",))


def test_rename_folder_case_only():
    c = sample()
    assert c.rename_folder(("Internal",), "internal") == ("internal",)
    with pytest.raises(ConfigError):
        c.rename_folder(("internal",), "Customers")


def test_duplicate_repo_rejected():
    c = sample()
    with pytest.raises(ConfigError):
        c.add_project(("Internal",), Project("Other name", "pcb_engineering/MOTOR"))


def test_config_repo_initialize_and_concurrent_mutations(git, make_bare, tmp_path):
    url = make_bare("config")
    alice = ConfigRepo(git, tmp_path / "alice", url)
    bob = ConfigRepo(git, tmp_path / "bob", url)

    assert alice.open() is False  # empty repository
    alice.initialize(Config(name="PCBs"))
    assert (tmp_path / "alice" / CONFIG_FILE).exists()
    with pytest.raises(ConfigError):
        alice.initialize(Config(name="again"))

    assert bob.open() is True
    alice.mutate(lambda c, _r: c.add_folder((), "From Alice"), "alice")
    # Bob's clone is now stale; his change must be applied on top of Alice's, not overwrite it.
    result = bob.mutate(lambda c, _r: c.add_folder((), "From Bob"), "bob")
    assert {f.name for f in result.root.folders} == {"From Alice", "From Bob"}
    alice.sync()
    assert {f.name for f in alice.load().root.folders} == {"From Alice", "From Bob"}


def test_mutate_without_change_makes_no_commit(git, make_bare, tmp_path):
    repo = ConfigRepo(git, tmp_path / "c", make_bare("config"))
    repo.open()
    repo.initialize(Config(name="PCBs"))
    before = git.run("rev-parse", "HEAD", cwd=repo.path)
    repo.mutate(lambda c, _r: None, "noop")
    assert git.run("rev-parse", "HEAD", cwd=repo.path) == before


def test_preview_files_committed(git, make_bare, tmp_path):
    url = make_bare("config")
    repo = ConfigRepo(git, tmp_path / "c", url)
    repo.open()
    repo.initialize(Config(name="PCBs"))
    repo.mutate(lambda c, r: r.preview_file("abc").write_bytes(b"png"), "preview")
    other = ConfigRepo(git, tmp_path / "other", url)
    other.open()
    assert other.preview_file("abc").read_bytes() == b"png"


def test_project_templates():
    c = sample()
    assert c.set_template(" 2-Layer ", "PCB_Engineering/motor") == "2-Layer"
    assert c.template_of("pcb_engineering/MOTOR") == "2-Layer"
    assert c.find_template("2-layer") == "2-Layer"
    c.set_template("Motor base", "PCB_Engineering/motor")  # renames: a project is at most one template
    assert c.templates == {"Motor base": "PCB_Engineering/motor"}
    c.set_template("motor BASE", "PCB_Engineering/jig")  # replaces the template of that name
    assert c.templates == {"motor BASE": "PCB_Engineering/jig"}
    assert c.template_of("PCB_Engineering/motor") is None
    for bad in ("a:b", ".hidden", ""):
        with pytest.raises(ConfigError):
            c.set_template(bad, "PCB_Engineering/motor")
    again = Config.from_dict(json.loads(json.dumps(c.to_dict())))
    assert again.templates == c.templates
    c.remove_template("motor BASE")
    assert c.templates == {}


def test_template_folders_listed_and_replaced(git, make_bare, tmp_path):
    url = make_bare("config")
    repo = ConfigRepo(git, tmp_path / "c", url)
    repo.open()
    repo.initialize(Config(name="PCBs"))

    def add_folder(_c, r: ConfigRepo):
        (r.templates_dir / "4-Layer").mkdir(parents=True)
        (r.templates_dir / "4-Layer" / "Board.kicad_pro").write_text("{}")

    repo.mutate(add_folder, "template folder")
    other = ConfigRepo(git, tmp_path / "other", url)
    other.open()
    assert list(other.template_folders()) == ["4-Layer"]
    assert other.find_template_folder("4-layer") == "4-Layer"

    def replace(c: Config, r: ConfigRepo):
        c.set_template("4-layer", "PCB_Engineering/four-layer")
        r.remove_template_folder("4-layer")

    other.mutate(replace, "replace")
    repo.sync()
    assert repo.template_folders() == {}
    assert repo.load().templates == {"4-layer": "PCB_Engineering/four-layer"}


def test_legacy_template_folder_still_offered(git, make_bare, tmp_path):
    repo = ConfigRepo(git, tmp_path / "c", make_bare("config"))
    repo.open()
    repo.initialize(Config(name="PCBs"))
    (repo.path / "template").mkdir()
    (repo.path / "template" / "T.kicad_pro").write_text("{}")
    assert list(repo.template_folders()) == ["Team template"]


def _order(**kw) -> Order:
    fields = {
        "project_id": "m",
        "repo": "PCB_Engineering/motor",
        "project_name": "Motor Controller",
        "commit": "a" * 40,
        "manufacturer": "JLCPCB",
        "ordered_on": "2026-11-20",
        "quantity": 5,
    }
    return Order(**{**fields, **kw})


def test_orders_round_trip_and_format():
    c = sample()
    assert c.to_dict()["format"] == 1  # no orders: older versions can still read it
    c.add_order(_order(id="o1", notes="black mask", tag="ordered/2026-11-20-JLCPCB"))
    d = json.loads(json.dumps(c.to_dict()))
    assert d["format"] == 2
    again = Config.from_dict(d)
    assert again.to_dict() == c.to_dict()
    assert again.find_order("o1").notes == "black mask"
    with pytest.raises(ConfigError, match="newer version"):
        Config.from_dict({**d, "format": 4})


def test_old_config_without_orders_is_read():
    old = {"format": 1, "name": "PCBs", "folders": [], "projects": [{"id": "x", "name": "X", "repo": "o/x"}]}
    c = Config.from_dict(old)
    assert c.orders == []
    assert c.find_project("x")[1].name == "X"


def test_order_operations():
    c = sample()
    c.add_order(_order(id="o1", ordered_on="2026-10-01", manufacturer=" Aisler "))
    c.add_order(_order(id="o2", ordered_on="2026-11-01"))
    c.add_order(_order(id="o3", ordered_on="2026-11-05", manufacturer="jlcpcb"))
    c.add_order(_order(id="j1", project_id="j", ordered_on="2026-09-01"))
    assert c.find_order("o1").manufacturer == "Aisler"  # trimmed
    assert [o.id for o in c.orders_for("m")] == ["o3", "o2", "o1"]
    assert c.manufacturers() == ["JLCPCB", "Aisler"]  # most used first, case-insensitive
    c.update_order("o2", quantity=10, notes="ENIG")
    assert (c.find_order("o2").quantity, c.find_order("o2").notes) == (10, "ENIG")
    for bad in ({"manufacturer": "  "}, {"quantity": 0}, {"ordered_on": "yesterday"}):
        with pytest.raises(ConfigError):
            c.update_order("o2", **bad)
    c.remove_order("o1")
    with pytest.raises(ConfigError):
        c.find_order("o1")
    c.remove_project("m")  # orders outlive the project
    assert [o.id for o in c.orders_for("m")] == ["o3", "o2"]
    assert [o["id"] for o in c.to_dict()["orders"]] == ["j1", "o2", "o3"]  # stable order in the file


def test_partdb_round_trip_and_format():
    c = sample()
    c.set_partdb_url("https://partdb.example.com/")
    assert c.partdb_url == "https://partdb.example.com"
    c.set_partdb_assignment("m", 47)
    c.set_partdb_assignment("m", 47, 99)
    d = json.loads(json.dumps(c.to_dict()))
    assert d["format"] == 3
    again = Config.from_dict(d)
    assert again.to_dict() == c.to_dict()
    project = again.find_project("m")[1]
    assert (project.partdb_parent, project.partdb_project) == (47, 99)
    assert again.find_project("j")[1].partdb_parent is None

    again.set_partdb_assignment("m", 50)  # a new parent gets its own subproject
    assert (again.find_project("m")[1].partdb_parent, again.find_project("m")[1].partdb_project) == (50, None)
    again.set_partdb_assignment("m", None)
    again.set_partdb_url("")
    assert again.to_dict()["format"] == 1
    assert "partdb_parent" not in again.to_dict()["folders"][0]["folders"][0]["projects"][0]


def test_new_project_name_must_be_unique():
    c = sample()
    with pytest.raises(ConfigError, match="Customers/ACME"):
        c.check_new_name("  motor CONTROLLER ")
    with pytest.raises(ConfigError):
        c.check_new_name(" ")
    assert c.check_new_name(" Motor Controller v2 ") == "Motor Controller v2"
    assert c.find_name("test jig")[1].id == "j"
    assert c.find_name("Nothing") is None
