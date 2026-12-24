"""The list commands print a table for people, and their data with --json."""
import json

import pytest

from agent_fleet import config, dispatcher, events, listing


def out(capsys, *args):
    assert dispatcher.main(list(args)) == 0
    return capsys.readouterr().out


@pytest.fixture
def machine():
    config.set_value('host', 'pc-a')
    config.set_value('ledger', '~/ledger')
    config.set_value('ui_items', [{'id': 'reviewer', 'where': 'task', 'value': '{reviewer}'}])
    events.emit('work_completed', 'first\nline', 'run-1')


@pytest.mark.parametrize('command, shown', [
    (['ui', 'list'], 'reviewer  task  value  settings'), (['lang', 'list'], 'translated  built-in'),
    (['new', '--list'], 'built-in'), (['events', 'list'], 'work_completed  run-1  first line')])
def test_a_list_is_a_table_and_json_with_the_option(machine, capsys, command, shown):
    text = out(capsys, *command)
    assert shown in text and not text.startswith(('[', '{'))
    rows = json.loads(out(capsys, *command, '--json'))
    assert len(rows) == len(text.splitlines())


def test_runs_and_an_empty_list(machine, capsys):
    assert out(capsys, 'runs').strip() == 'nothing to list' and json.loads(out(capsys, 'runs', '--json')) == []
    assert listing.runs(['a-1', 'b-2']) == 'a-1\nb-2'


def test_wide_characters_keep_the_columns_aligned():
    assert listing.table([('作業', 'x'), ('ab', 'y')]) == ['作業  x', 'ab    y']
