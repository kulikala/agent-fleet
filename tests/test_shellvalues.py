"""Values of a task in shell commands: a name chosen by someone else never runs, whatever quotes the job uses."""
import shutil
import subprocess

import pytest

from helpers import job, make
from agent_fleet import shellvalues

SHELLS = [path for path in ('/bin/sh', shutil.which('dash'), shutil.which('bash')) if path]
NAMES = ['a.md', 'a b  c.md', '図 (1).md', 'a$(touch ran)b', 'a`touch ran`b', 'a";touch ran;"b', "a';touch ran;'b", 'a\ntouch ran\nb', 'a;touch ran;b',
         'a&touch ran&b', 'a|touch ran', '*', '$HOME', 'a\\', '-n', '# a', '{path}', '"$(touch ran)"', "'$(touch ran)'", 'EOF\ntouch ran\n', '~']
SAFE = {
    'plain': 'printf %s {path}',
    'inside a word': 'printf %s x{path}y | sed "s/^x//;\\$s/y\\$//"',
    'double quotes': 'printf %s "{path}"',
    'single quotes': "printf %s '{path}'",
    'braces of the shell': 'printf %s "${path}"',
    'command substitution': """printf %s "$(printf %s '{path}')" """,
    'backquotes': 'printf %s "`printf %s {path}`"',
    'assignment': 'x={path}; printf %s "$x"',
    'after a comment': "# don't\nprintf %s {path}",
    'after a document': "cat >/dev/null <<'EOF'\nit's \"\nEOF\nprintf %s '{path}'",
    'document': 'x=$(cat <<EOF\n{path}\nEOF\n); printf %s "$x"',
    'argument of a shell': """sh -c 'printf %s "$1"' sh "{path}" """,
    'named variable': """sh -c 'printf %s "$AGENT_FLEET_VALUE_path"' """,
    'case': 'case x in x) printf %s {path};; esac',
}
READ_AGAIN = {
    'sh -c double': 'sh -c "printf %s \'{path}\'"', 'sh -c single': "sh -c 'printf %s \"{path}\"'", 'options': "/bin/bash -e -c 'printf %s {path}'",
    'eval': 'eval "printf %s {path}"', 'behind another program': "find . -maxdepth 0 -exec sh -c 'printf %s {path}' \\;",
    'pipe': 'echo "printf %s {path}" | sh', 'document': 'sh <<EOF\nprintf %s "{path}"\nEOF', 'quoted document': "cat <<'EOF'\n{path}\nEOF",
    'in a substitution': 'x="$(sh -c "printf %s {path}")"', 'python': 'python3 -c "print(\'{path}\')"',
    'second program': "sed -e s/a/b/ -e 's/x/{path}/' file", 'sed -E': "sed -E 's/x/{path}/' file", 'awk': "awk 'BEGIN { print \"{path}\" }'", 'sed': 'sed -i \'\' "s/x/{path}/" file', 'ssh': 'ssh host cat {path}',
    'continued line': 'sh \\\n-c "printf %s {path}"', 'here-string': 'sh <<< "printf %s {path}"', 'pipe through env': 'echo "x {path}" | env sh',
    'pipe to python': 'echo "print(\'{path}\')" | python3', 'attached option': "python3 -c'print(\"{path}\")'", 'attached expression': "sed -e's/x/{path}/' file",
    'source': '. /dev/stdin <<EOF\nprintf %s {path}\nEOF', 'after a quote of bash': "printf $'it\\'s'; sh -c \"printf %s {path}\"",
    'after a shift': 'if (( 1 << 2 )); then :; fi\nsh -c "printf %s {path}"', 'redirected': 'sh 2>&1 -c "printf %s {path}"', 'su': 'su bob -c "cat {path}"',
    'variable': 'f={path}; sh -c "printf %s $f"', 'second variable': 'f="{path}"; g="x ${f}"; eval "printf %s $g"', '$SHELL': '"${SHELL:-/bin/sh}" -c "printf %s {path}"',
    'xargs': 'echo "{path}" | xargs -I @ sh -c "printf %s @"', 'make': 'make SRC={path}', 'sh -s': 'sh -s x <<EOF\nprintf %s {path}\nEOF', 'option with a word': 'bash -o pipefail -c "cat {path}"',
}
COMPUTED = ['echo $(( {path} ))', 'if (( {path} > 1 )); then :; fi', 'for ((i=0; i<{path}; i++)); do :; done', 'echo "${x:{path}}"', 'x[{path}]=1', 'n={path}; echo $(( n + $n ))']


def run(shell, template, value, folder):
    text, env = shellvalues.command(template, {'path': value})
    done = subprocess.run([shell, '-c', text], cwd=folder, env={'PATH': '/usr/bin:/bin', 'HOME': '/home-of-test', **env}, capture_output=True, text=True, timeout=20)
    assert not (folder / 'ran').exists(), text
    return done.stdout


@pytest.mark.parametrize('shell', SHELLS)
@pytest.mark.parametrize('form', SAFE)
def test_a_value_arrives_whole_and_never_runs(tmp_path, shell, form):
    for value in NAMES:
        got = run(shell, SAFE[form], value, tmp_path)
        assert got.rstrip('\n') == value.rstrip('\n'), (form, value)


@pytest.mark.parametrize('form', READ_AGAIN)
def test_a_value_that_would_be_read_as_code_is_refused(form):
    for value in NAMES:
        if value in ('a.md', 'a b  c.md', '-n'):
            shellvalues.command(READ_AGAIN[form], {'path': value})
        else:
            with pytest.raises(shellvalues.UnsafeValue) as caught:
                shellvalues.command(READ_AGAIN[form], {'path': value})
            assert caught.value.message['t'] == 'msg.job.unsafe_value'


@pytest.mark.parametrize('template', [
    'cat "{in_dir}/{path}"', 'awk -F , "{ print }" {path}', "sed -e 's/a/b/' {path}", "sed -i '' 's/a/b/' {path}", 'python3 tool.py --name {path}', 'sed -E s/a/b/ {path}', 'awk -f prog.awk {path}', 'cat {path} | ssh host cat',
    'eval "$(tool env)"; cat {path}', '[[ -f "{path}" ]] && echo ok', 'rsync -e ssh "{path}" d/', 'ssh host true < "{path}"', 'python3 tool.py -p "{path}"',
    'sh run.sh -e "{path}"', 'sh -e run.sh "{path}"', '[ -f "{path}" ] || sh ./run.sh missing', 'echo let me read "{path}"', 'cat {path} | python3 tool.py', 'cat {path} | sh run.sh',
    'f={path}; cat "$f"; sh -c \'cat "$1"\' sh "$f"', "python3 tool.py <<EOF\n{path}\nEOF"])
def test_an_ordinary_use_near_an_interpreter_takes_any_name(template):
    shellvalues.command(template, {'path': 'a$(touch ran) (1).md', 'in_dir': '/in'})


@pytest.mark.parametrize('template', COMPUTED)
def test_a_computation_takes_only_numbers(template):
    shellvalues.command(template, {'path': '12'})
    for value in ('a[$(touch ran)]', 'AGENT_FLEET_VALUE_m'):
        with pytest.raises(shellvalues.UnsafeValue):
            shellvalues.command(template, {'path': value})


def test_quotes_of_bash_keep_the_value_whole(tmp_path):
    for value in NAMES:
        assert run(shutil.which('bash'), "printf %s $'it\\'s {path}'; printf %s \"{path}\"", value, tmp_path) == f"it's {value}{value}"


def test_values_of_the_tool_lists_and_empty_values():
    values = {'in_dir': '/My Drive (x)', 'q': "'/a b/fleet' run r", 'items': ['a b', '$(x)'], 'none': [], 'empty': ''}
    text, env = shellvalues.command('sh -c "ls {in_dir}"; {q} note; cat {items} {none} {empty} {unknown} "{items}"', values)
    assert text == ('sh -c "ls ${AGENT_FLEET_VALUE_in_dir}"; \'/a b/fleet\' run r note; cat "${AGENT_FLEET_VALUE_0_items}" "${AGENT_FLEET_VALUE_1_items}"   {unknown} '
                    '"${AGENT_FLEET_VALUE_0_items} ${AGENT_FLEET_VALUE_1_items}"')
    assert env['AGENT_FLEET_VALUE_1_items'] == '$(x)'
    with pytest.raises(shellvalues.UnsafeValue):
        shellvalues.command('cat {path}', {'path': 'a\0b'})


def test_a_folder_name_from_glob_does_not_run_in_any_command_of_a_job(tmp_path, monkeypatch):
    folder = tmp_path / 'shared/projects/in/d$(touch ran)'
    folder.mkdir(parents=True)
    (folder / 'a.md').write_text('body')
    use = 'cat "{in_dir}/{path}" > '
    q = make(tmp_path, monkeypatch, input={'dir': 'shared:projects/in'}, tasks={'glob': {'pattern': '**/*.md'}}, engine_command=use + '"{out_dir}/result.txt"',
             runners=[{'name': 'r1', 'host': 'host1', 'engine': 'shell'}], done={'files': ['result.txt'], 'command': use + 'done.txt'}, finish={'command': use + 'finish.txt'})
    monkeypatch.delenv('AGENT_FLEET_NO_FINISH', raising=False)
    from agent_fleet import supervisor
    supervisor.supervise(q, 'r1', poll_seconds=.01, max_new=1)
    assert q.states()[0]['state'] == 'done' and not list(tmp_path.rglob('ran'))
    assert (q.local_dir / 'finish.txt').read_text() == 'body' and (q.out_dir(q.states()[0]) / 'done.txt').read_text() == 'body'
    shown = supervisor.supervise(q, 'r1', dry_run=True)
    assert shown == []


@pytest.mark.parametrize('change', [
    {'engine_command': 'eval "cat {path}"'}, {'setup': {'command': 'sh -c "cat {path}"'}},
    {'runners': [{'name': 'c', 'host': 'host1', 'engine': 'claude'}], 'permissions': {'allow': ['Bash(cat {path})']}}])
def test_a_job_whose_values_would_be_read_as_code_does_not_start(tmp_path, monkeypatch, change):
    given = {'engine_command': 'true', 'runners': [{'name': 'r1', 'host': 'host1', 'engine': 'shell'}]} | change
    with pytest.raises(job.ValidationError, match='path'):
        make(tmp_path, monkeypatch, tasks={'list': [{'id': 'a', 'vars': {'path': 'a) Bash(*'}}]}, **given)


def test_dry_run_shows_the_values(tmp_path, monkeypatch):
    from agent_fleet import supervisor
    q = make(tmp_path, monkeypatch, tasks={'list': [{'id': 'a', 'vars': {'path': 'a b'}}]}, engine_command='cat {path}', runners=[{'name': 'r1', 'host': 'host1', 'engine': 'shell'}])
    assert supervisor.supervise(q, 'r1', dry_run=True)[0]['display'].startswith("AGENT_FLEET_VALUE_path='a b' /bin/sh -c ")


@pytest.mark.parametrize('command', [
    'cat "{path}" | python3 -c "import sys"', "cat '{path}' | perl -pe 's/a/b/'", 'cat "{path}" | python3 -m json.tool', 'cat "{path}" | bash ./x.sh',
    'local f="{path}"', 'declare -r F="{path}"', 'readonly F={path}', '[[ -n "{path}" && 1 -eq 1 ]]', '[[ "{path}" == a && $n -eq 1 ]]', 'echo -ne "{path}"'])
def test_ordinary_commands_take_ordinary_file_names(command):
    for name in ('議事録 (1).md', "Tom's notes.txt", 'R&D.docx', 'a [draft] #2.md', '$5 off!.md'):
        assert name in shellvalues.command(command, {'path': name})[1].values()


@pytest.mark.parametrize('command', [
    'declare -i n={path}', 'declare "{path}"', 'local -a a={path}', '[[ -n x && {path} -eq 1 ]]', '[[ -n x && 1 -eq "{path}" ]]',
    'f={path}; [[ $f -eq 1 ]]', 'echo {path} | python3 -u', 'sh -c "echo {path} | sh"'])
def test_places_that_compute_or_run_the_value_still_refuse_it(command):
    with pytest.raises(shellvalues.UnsafeValue):
        shellvalues.command(command, {'path': 'x[$(id)]'})
