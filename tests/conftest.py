"""Setup shared by every test."""
import os
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / 'skills' / 'dispatch-tasks' / 'scripts'
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.dont_write_bytecode = True


@pytest.fixture(autouse=True)
def fleet_folders_in_tmp(tmp_path, monkeypatch):
    """Keep the settings, the state and the home folder of every test below tmp_path: the real ~/.config/agent-fleet,
    ~/.local/state/agent-fleet and timers are never touched."""
    from agent_fleet import config
    for name in [n for n in os.environ if n.startswith('AGENT_FLEET_')]:
        monkeypatch.delenv(name)
    monkeypatch.setenv('AGENT_FLEET_CONFIG', str(tmp_path / '.fleet-config' / 'config.yaml'))
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / '.fleet-state'))
    monkeypatch.setenv('AGENT_FLEET_TIMER', 'off')
    monkeypatch.setenv('AGENT_FLEET_EVENTS_POLL', '0.05')
    # Places written as ~/... resolve below tmp_path in this process. Child processes keep the real HOME (uv needs it).
    monkeypatch.setattr(config, 'home', lambda: tmp_path / 'home')
    # The agent programs count as installed on every machine that runs the tests: stand-ins that do nothing come first
    # on PATH (also for child processes). A test about a missing program changes PATH itself.
    stand_ins = tmp_path / '.fleet-bin'
    stand_ins.mkdir()
    for name in ('claude', 'codex', 'opencode', 'sidecar-agent'):
        (stand_ins / name).write_text('#!/bin/sh\nexit 1\n')
        (stand_ins / name).chmod(0o755)
    monkeypatch.setenv('PATH', f'{stand_ins}{os.pathsep}{os.environ.get("PATH", "")}')
