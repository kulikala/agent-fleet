"""Link providers: the built-in ones (local, sharepoint, command), one from a plugin folder, and the `links` of a status."""
import json
import stat

import pytest

from helpers import make, setup_env, status, use_pc
from agent_fleet.plugins import links


def make_in(monkeypatch, tmp_path, output, place="defs/test", **more):
    return make(tmp_path, monkeypatch, place=place, output=output, runners=[{"name": "r1", "host": "host1", "engine": "shell"}], **more)


def fill(template, base, path):
    """What the page does with a template: {base}, {path}, {name}, {parent} and {/parent} of a path below the folder."""
    from urllib.parse import quote
    parts = [p for p in path.split("/") if p]
    parent = "/".join(quote(p, safe="") for p in parts[:-1])
    values = {"base": base, "path": "/".join(quote(p, safe="") for p in parts), "name": quote(parts[-1], safe=""), "parent": parent, "/parent": "/" + parent if parent else ""}
    for key, value in values.items():
        template = template.replace("{" + key + "}", value)
    return template


# ---- sharepoint ----

SITE = "https://sharepoint.example.com/sites/A/Shared Documents/\u7ba1\u7406/"
BASE = "https://sharepoint.example.com/sites/A/Shared%20Documents/%E7%AE%A1%E7%90%86/50_%E4%BD%9C%E6%A5%AD"
ONLY_HERE = "only-on-this-machine"
VIEWER = "https://sharepoint.example.com/sites/A/Shared%20Documents/Forms/AllItems.aspx"
HERE = "%2Fsites%2FA%2FShared%20Documents%2F%E7%AE%A1%E7%90%86%2F50_%E4%BD%9C%E6%A5%AD"   # the server path of the synced folder, as a query value


def sharepoint(tmp_path, monkeypatch, setting):
    """A shared root whose projects/ folder is a link into a folder that a site syncs, and the link setting for that site."""
    shared = setup_env(tmp_path, monkeypatch)
    synced = tmp_path / ONLY_HERE / "site"
    (synced / "50_\u4f5c\u696d").mkdir(parents=True)
    (shared / "projects").symlink_to(synced / "50_\u4f5c\u696d")
    use_pc(tmp_path, monkeypatch, "host1", own=False, roots={"shared": str(shared), "site": str(synced)}, links=setting)
    return shared


def test_sharepoint_link_is_built_from_the_setting(tmp_path, monkeypatch):
    sharepoint(tmp_path, monkeypatch, [{"provider": "sharepoint", "root": "site:", "url": SITE}])
    found = links.spec("shared:projects/out")                                    # also for a folder that does not exist yet
    assert found == {"provider": "sharepoint", "label": "SharePoint", "folder": BASE + "/out", "child": "{base}/{path}", "file": VIEWER + "?id=" + HERE + "%2Fout%2F{path}&parent=" + HERE + "%2Fout{/parent}"}
    assert links.spec("~/x") is None and links.spec("shared:other/out") is None and links.spec("") is None
    assert links.spec("shared:projects/a#1/50% \u306e?\u6848")["folder"] == BASE + "/a%231/50%25%20%E3%81%AE%3F%E6%A1%88"


@pytest.mark.parametrize("setting", [None, "x", [], ["x"], [{"provider": "other", "root": "site:", "url": SITE}],
                                     [{"provider": "sharepoint", "root": "site:", "url": SITE.replace("https:", "http:")}],
                                     [{"provider": "sharepoint", "root": "site:", "url": SITE.replace("https:", "javascript:")}],
                                     [{"provider": "sharepoint", "root": "missing:", "url": SITE}],
                                     [{"provider": "sharepoint", "root": "/abs", "url": SITE}],
                                     [{"provider": "sharepoint", "root": "site:", "url": SITE + "?a=1"}]])
def test_no_link_without_a_usable_setting(tmp_path, monkeypatch, setting):
    sharepoint(tmp_path, monkeypatch, setting)
    assert links.spec("shared:projects/out") is None


def test_public_status_has_the_finished_url_but_not_the_real_path(tmp_path, monkeypatch):
    sharepoint(tmp_path, monkeypatch, [{"provider": "sharepoint", "root": "site:", "url": SITE}])
    q = make_in(monkeypatch, tmp_path, {"dir": "shared:projects/out"})
    data = status.build_status(q)
    assert status.public_status(data)["links"]["output"]["folder"].endswith("/50_%E4%BD%9C%E6%A5%AD/out")
    assert ONLY_HERE not in status.dumps(data)
    other = make_in(monkeypatch, tmp_path, {"dir": "~/work/out"}, "defs/other")
    assert status.build_status(other)["links"] == {"input": None, "output": None}


def test_sharepoint_templates_open_folders_and_files_below_the_place(tmp_path, monkeypatch):
    from urllib.parse import parse_qs, urlsplit
    sharepoint(tmp_path, monkeypatch, [{"provider": "sharepoint", "root": "site:", "url": SITE}])
    found = links.spec("shared:projects/out")
    assert fill(found["child"], found["folder"], "task 1/\u56f3") == BASE + "/out/task%201/%E5%9B%B3"
    opened = urlsplit(fill(found["file"], found["folder"], "task 1/a&b #1.md"))
    assert opened.scheme == "https" and opened.path == "/sites/A/Shared%20Documents/Forms/AllItems.aspx"   # the viewer of the document library
    query = parse_qs(opened.query)
    assert query == {"id": ["/sites/A/Shared Documents/\u7ba1\u7406/50_\u4f5c\u696d/out/task 1/a&b #1.md"], "parent": ["/sites/A/Shared Documents/\u7ba1\u7406/50_\u4f5c\u696d/out/task 1"]}
    # a file directly in the folder: its parent is the folder itself, without a trailing slash
    direct = parse_qs(urlsplit(fill(found["file"], found["folder"], "report.md")).query)
    assert direct == {"id": ["/sites/A/Shared Documents/\u7ba1\u7406/50_\u4f5c\u696d/out/report.md"], "parent": ["/sites/A/Shared Documents/\u7ba1\u7406/50_\u4f5c\u696d/out"]}
    # the place is the synced folder itself: the folder URL is the URL of the settings
    assert links.spec("site:")["folder"] == "https://sharepoint.example.com/sites/A/Shared%20Documents/%E7%AE%A1%E7%90%86"
    # a library that is not below /sites/ or /teams/ is the first part of the path
    use_pc(tmp_path, monkeypatch, "host1", own=False, links=[{"provider": "sharepoint", "root": "site:", "url": "https://sharepoint.example.com/Docs/x"}])
    assert links.spec("shared:projects/out")["file"].startswith("https://sharepoint.example.com/Docs/Forms/AllItems.aspx?id=%2FDocs%2Fx%2F50_")
    # a place that is a site and not yet a library has no viewer, only folders
    use_pc(tmp_path, monkeypatch, "host1", own=False, links=[{"provider": "sharepoint", "root": "site:", "url": "https://sharepoint.example.com/sites/A"}])
    found = links.spec("site:")
    assert found["folder"] == "https://sharepoint.example.com/sites/A" and found["file"] is None and found["child"] == "{base}/{path}"


def test_the_first_entry_whose_root_contains_the_place_decides(tmp_path, monkeypatch):
    shared = sharepoint(tmp_path, monkeypatch, [{"provider": "local", "root": "shared:projects/private"}, {"provider": "sharepoint", "root": "site:", "url": SITE}])
    (shared / "projects" / "private").mkdir()
    assert links.spec("shared:projects/private/out") is None                   # `local` keeps the wider entry from linking it
    assert links.spec("shared:projects/out")["provider"] == "sharepoint"


# ---- command ----

def script(tmp_path, body):
    path = tmp_path / "tools" / "link-for"
    path.parent.mkdir(exist_ok=True)
    path.write_text("#!/bin/sh\necho run >> \"$(dirname \"$0\")/calls\"\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def calls(tmp_path):
    return len((tmp_path / "tools" / "calls").read_text().splitlines())


def test_command_provider_reads_one_url_or_a_link_spec(tmp_path, monkeypatch):
    shared = setup_env(tmp_path, monkeypatch)
    (shared / "projects").mkdir()
    tool = script(tmp_path, 'echo "https://files.example.com/open?p=$(basename "$1")&w=$AGENT_FLEET_PLACE"\n')
    use_pc(tmp_path, monkeypatch, "host1", own=False, links=[{"provider": "command", "root": "shared:projects", "command": str(tool), "label": "Files"}])
    want = {"provider": "command", "label": "Files", "folder": "https://files.example.com/open?p=out&w=shared:projects/out", "child": None, "file": None}
    assert links.spec("shared:projects/out") == want and links.spec("shared:projects/out") == want
    assert calls(tmp_path) == 1                                                   # once per place: the answer is kept
    assert links.spec("shared:projects/in")["folder"].endswith("p=in&w=shared:projects/in") and calls(tmp_path) == 2
    assert links.spec("shared:other") is None and calls(tmp_path) == 2            # outside the root the command is not asked
    spec = {"folder": "https://files.example.com/f/1", "child": "{base}/{path}", "file": "https://files.example.com/view?f={path}&n={name}", "label": "Viewer", "extra": 1}
    tool = script(tmp_path, f"cat <<'END'\n{json.dumps(spec)}\nEND\n")
    use_pc(tmp_path, monkeypatch, "host1", own=False, links=[{"provider": "command", "root": "shared:projects", "command": [str(tool), "--json"]}])
    assert links.spec("shared:projects/out") == {"provider": "command", "label": "Viewer", "folder": spec["folder"], "child": spec["child"], "file": spec["file"]}


@pytest.mark.parametrize("body,why", [
    ("exit 3\n", "exit code 3"),
    ("echo http://files.example.com/x\n", "neither one https URL nor JSON"),
    ("echo 'https://a.example.com/x https://b.example.com/y'\n", "neither one https URL nor JSON"),
    ("echo '{\"folder\": \"javascript:alert(1)\"}'\n", "no https URL"),
    ("echo '{broken'\n", "not JSON"),
    ("sleep 5\n", "no answer within 0.5 seconds"),
])
def test_command_provider_failures_give_no_link_and_a_warning(tmp_path, monkeypatch, capsys, body, why):
    shared = setup_env(tmp_path, monkeypatch)
    (shared / "projects").mkdir()
    tool = script(tmp_path, body)
    use_pc(tmp_path, monkeypatch, "host1", own=False, links=[{"provider": "command", "root": "shared:projects", "command": str(tool)} | ({"timeout": 0.5} if "sleep" in body else {})])
    assert links.spec("shared:projects/out") is None
    err = capsys.readouterr().err
    assert why in err and "shared:projects/out" in err and str(tmp_path) not in err   # the warning names the place as written, not its path
    (tmp_path / "tools" / "calls").unlink(missing_ok=True)
    assert links.spec("shared:projects/out") is None and not (tmp_path / "tools" / "calls").exists()   # not asked again right away
    assert capsys.readouterr().err == ""


def test_templates_that_could_leave_https_are_dropped(tmp_path, monkeypatch):
    shared = setup_env(tmp_path, monkeypatch)
    (shared / "projects").mkdir()
    spec = {"folder": "https://files.example.com/f", "child": "javascript:{path}", "file": "{path}", "label": {"t": "ui.copy_path.open", "a": {}}}
    tool = script(tmp_path, f"cat <<'END'\n{json.dumps(spec)}\nEND\n")
    use_pc(tmp_path, monkeypatch, "host1", own=False, links=[{"provider": "command", "root": "shared:projects", "command": str(tool)}])
    assert links.spec("shared:projects/out") == {"provider": "command", "label": {"t": "ui.copy_path.open", "a": {}}, "folder": "https://files.example.com/f", "child": None, "file": None}


# ---- a provider from a plugin folder ----

PLUGIN = '''
from agent_fleet.plugins.links import Provider


class Wiki(Provider):
    name = "wiki"
    label = "Wiki"

    def link(self, place, setting):
        if setting.get("fail"):
            raise RuntimeError(str(place.path))
        base = setting["site"].rstrip("/") + "/" + "/".join(place.relative.parts)
        return {"folder": base, "child": "{base}/{path}", "file": setting.get("file")}


LINK_PROVIDERS = [Wiki(), object()]
'''


def test_a_provider_of_the_plugin_folder_makes_the_links_of_a_status(tmp_path, monkeypatch, capsys):
    shared = setup_env(tmp_path, monkeypatch)
    (shared / "projects").mkdir()
    folder = tmp_path / ".fleet-config" / "plugins"
    folder.mkdir(parents=True)
    (folder / "wiki.py").write_text(PLUGIN)
    use_pc(tmp_path, monkeypatch, "host1", own=False, links=[{"provider": "wiki", "root": "shared:projects", "site": "https://wiki.example.com/files/"}])
    assert links.providers()["wiki"].source == str(folder / "wiki.py") and "LINK_PROVIDERS" in capsys.readouterr().err   # what is not a provider is skipped with a warning
    q = make_in(monkeypatch, tmp_path, {"dir": "shared:projects/out"}, input={"dir": "shared:projects/in"})
    data = status.public_status(status.build_status(q))
    assert data["links"] == {
        "input": {"provider": "wiki", "label": "Wiki", "folder": "https://wiki.example.com/files/in", "child": "{base}/{path}", "file": None},
        "output": {"provider": "wiki", "label": "Wiki", "folder": "https://wiki.example.com/files/out", "child": "{base}/{path}", "file": None}}
    from agent_fleet import parts
    assert json.loads(parts.cut(data, lambda name: None)["base"])["links"] == data["links"]      # in the base part
    # an http site gives no link; a provider that raises gives none either, and its message does not carry the path
    use_pc(tmp_path, monkeypatch, "host1", own=False, links=[{"provider": "wiki", "root": "shared:projects", "site": "http://wiki.example.com"}])
    assert links.spec("shared:projects/out") is None
    use_pc(tmp_path, monkeypatch, "host1", own=False, links=[{"provider": "wiki", "root": "shared:projects", "site": "x", "fail": True}])
    capsys.readouterr()
    assert links.spec("shared:projects/out") is None
    err = capsys.readouterr().err
    assert "wiki" in err and str(tmp_path) not in err
