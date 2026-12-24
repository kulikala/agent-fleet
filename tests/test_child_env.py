"""The commands a user adds find `agent-fleet` under the timer's PATH."""
from agent_fleet import events, shim


def test_added_command_finds_the_tool_without_it_on_path(monkeypatch):
    launcher = shim.ensure()
    monkeypatch.setenv('PATH', '/usr/bin:/bin')
    rc, _ = events.run_command(f'test "$(command -v agent-fleet)" = "{launcher}"', '', 10)
    assert rc == 0
