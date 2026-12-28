"""The values of a task in a shell command of a job definition.

A value can come from a file name that anyone who can write to the input folder chose, so it never becomes part of the
command's text: it goes into an environment variable, and `{name}` becomes a reference to that variable. The shell does
not read the content of a variable as code, so even a wrong guess about the quotes around `{name}` cannot run it.

A second reading is different: the text that `eval`, `sh -c` or `ssh` gets is read as code after the variable was put
in. A value goes there only when it has no character with a meaning in code. Which places are read again is found from
the words of the command; a program this module does not know is not noticed."""
import re
import shlex

from . import i18n, names
from .i18n import msg

NAME = re.compile(r'\{([A-Za-z_][A-Za-z_0-9]*)\}')
# Set by the tool or the owner of the machine, never by a task (Queue.values puts them over the task's vars)
OWN = {'task_id', 'gen', 'runner', 'in_dir', 'out_dir', 'output_dir', 'local_dir', 'q'}
SPECIAL = re.compile(r"""[\x00-\x1f\x7f`$"'\\;&|<>()*?\[\]{}~#!^]""")
NUMBER = re.compile(r'[-+]?[0-9][0-9A-Za-z_.]*')
READS_ALL = {'eval', 'ssh'}
READS_ALL_FIRST = {'let', 'trap', 'make', 'gmake'}     # ordinary words anywhere else
DECLARES = {'declare', 'typeset', 'local', 'readonly'}      # `name=value` is no code, unless the name is a number or an array
IN_TEST = re.compile(r'(?:^|\s)\[\[\s(?:(?!\s\]\]).)*$', re.S)       # `[[ a -eq b ]]` computes a and b
COMPARED_AFTER = {quote: re.compile(rest + r'\S*\s+-(?:eq|ne|lt|le|gt|ge)\s') for quote, rest in
                  {'command': '', 'double': r'[^"]*"', 'single': r"[^']*'"}.items()}
COMPARED_BEFORE = re.compile(r'\s-(?:eq|ne|lt|le|gt|ge)\s+(?:"[^"]*|\'[^\']*|[^\s"\']*)$')
BEFORE_COMMAND = {'sudo', 'env', 'command', 'exec', 'nohup', 'time', 'builtin', 'if', 'then', 'else', 'elif', 'do', 'while', 'until', '!', '{'}
PROGRAMS = r'(?:(?:ba|z|da|k|c|tc|fi)?sh|python[\d.]*|perl[\d.]*|ruby[\d.]*|node|php|osascript)'
INTERPRETER = re.compile(PROGRAMS + r'|su|\.|source')
SHELL_VARIABLE = re.compile(r'["\']?\$\{?SHELL\b')
CODE_OPTION = re.compile(r'-[A-Za-z]*[ceEpr]|--(?:eval|print|command)')
CODE_ATTACHED = re.compile(r'(?:-[A-Za-z]*[ceEpr]|--(?:eval|print|command)=)["\'{$]')
FILTER_ATTACHED = re.compile(r'(?:-[A-Za-z]*e|--expression=)["\'{$]')
TAKES_WORD = re.compile(r'[-+][A-Za-z]*[oOWXI]|--rcfile|--init-file|--require')
SCRIPT_FIRST = {'awk', 'gawk', 'mawk', 'nawk', 'sed', 'gsed'}      # the first word that is no option is a program
# A program that runs what it reads: the last of a pipe without a script of its own, or behind `xargs -I`
PIPED = re.compile(r'(?<!\|)\|&?(?!\|)\s*(?:(?:sudo|env|command|exec|nohup)\s+)*["\']?(?:[^\s"\']*/)?' + PROGRAMS +
                   r'["\']?(?:\s+-s\b|(?:\s+-(?!(?:[A-Za-z]*[ceEpr]|-eval|-print|-command)\b)[\w-]*)*(?=["\'`]|\s*(?:$|[;&|)<>\n`])))|\bxargs\b[^|;&\n]*\s(?:-I|-i|--replace)[^|;&\n]*\s(?:\S*/)?' + PROGRAMS + r'\b')
ASSIGNED = re.compile(r'([A-Za-z_][A-Za-z_0-9]*)\+?=')
COMPUTED = re.compile(r'[A-Za-z_][A-Za-z_0-9]*\[[^\]]*|.*\$\{[A-Za-z_][A-Za-z_0-9]*(?::(?![-+=?])[^}]*|\[[^\]}]*)', re.S)    # x[…], ${x:…}
VARIABLE = re.compile(r'\$\{?([A-Za-z_][A-Za-z_0-9]*)')


class UnsafeValue(ValueError):
    """A value that would be read as code. `message` is the message object for the ledger."""

    def __init__(self, name, value):
        self.message = msg('msg.job.unsafe_value', name=name, value=i18n.clip(repr(value), 120))
        super().__init__(i18n.render(self.message))


def _items(value):
    return [str(item) for item in value] if isinstance(value, list) else [str(value)]


def guard(text, values):
    """Refuse a text such as a permission rule, which has no quotes, when a task's value in it has a special character."""
    for name in dict.fromkeys(NAME.findall(text)):
        if name in values and name not in OWN:
            for item in _items(values[name]):
                if ',' in item or SPECIAL.search(item):
                    raise UnsafeValue(name, item)


class _Command:
    """One simple command while it is read: its current word, and whether that word is code for a program."""

    def __init__(self, end=''):
        self.end = end
        self.reset()

    def reset(self):
        self.word, self.last, self.first = '', '', True     # first: the program's own name is still to come
        self.all = self.code_next = self.skip_next = self.file_next = False
        self.declares = False                               # `declare`: its words are code unless they are `name=value`
        self.interpreter = self.stdin = False               # an interpreter without a script yet; does it run its input
        self.filter = self.script = False                   # awk or sed; is its program still to come

    def finish_word(self):
        word, self.word = self.word, ''
        if not word:
            return
        base, first, last = word.strip('\'"').rsplit('/', 1)[-1], self.first, self.last
        self.last = word
        if self.file_next:
            self.file_next = False
            return
        self.first = first and (base in BEFORE_COMMAND or word.startswith('-') or bool(ASSIGNED.match(word)))
        if self.skip_next:
            self.skip_next = False
        elif self.code_next and not word.startswith('-'):
            self.code_next = False
        elif base in READS_ALL and last not in ('-e', '--rsh') or first and base in READS_ALL_FIRST:
            self.all = True
        elif first and base in DECLARES:
            self.declares = True
        elif self.declares and re.fullmatch(r'-[A-Za-z]*[aAin][A-Za-z]*', word):
            self.all = True
        elif INTERPRETER.fullmatch(base) and not (self.interpreter and base in ('.', 'source')) or SHELL_VARIABLE.match(word):
            self.interpreter = 'su' if base == 'su' else True
            self.stdin = True
        elif base in SCRIPT_FIRST:
            self.filter = self.script = True
        elif self.interpreter and CODE_OPTION.fullmatch(word):
            self.code_next = True
        elif self.interpreter and TAKES_WORD.fullmatch(word):
            self.skip_next = True
        elif self.interpreter and word == '-s':
            self.interpreter = False                        # the words after it are arguments, the input is the script
        elif self.interpreter and self.interpreter != 'su' and not word.startswith('-') and word != '/dev/stdin':
            self.interpreter = self.stdin = False           # its script: what follows are arguments
        elif self.filter and word in ('-e', '--expression'):
            self.code_next, self.script = True, False
        elif self.filter and word in ('-v', '-F', '-f'):
            self.script = self.script and word != '-f'      # the program is in a file
            self.skip_next = True
        elif self.filter and FILTER_ATTACHED.match(word):
            self.script = False
        elif self.script and word.strip('\'"') and not word.startswith('-'):
            self.script = False

    @property
    def code(self):
        if self.file_next:
            return False
        return bool(self.all or self.declares and not ASSIGNED.match(self.word) or self.code_next or self.interpreter and CODE_ATTACHED.match(self.word + '{') or self.filter and FILTER_ATTACHED.match(self.word + '{')
                    or self.script and not self.skip_next and not self.word.startswith('-'))


class _Reader:
    def __init__(self, values, code=False):
        self.values, self.code, self.env, self.assigned = values, code, {}, {}

    def refuse(self, name, kind=''):
        """Refuse the value of {name} where it is read as code. A computation reads even a plain word as a variable."""
        for item in _items(self.values[name]):
            if name not in OWN and (SPECIAL.search(item) or kind == 'arithmetic' and not NUMBER.fullmatch(item)):
                raise UnsafeValue(name, item)

    def put(self, name, kind, code):
        """What stands for {name} in this place."""
        value = self.values[name]
        if name == 'q':
            return _items(value)[0]          # words the tool itself quoted
        items = _items(value)
        if any('\0' in item for item in items):
            raise UnsafeValue(name, next(item for item in items if '\0' in item))
        if code or kind == 'literal':
            self.refuse(name, kind)
        if kind == 'literal':                # no variable is read here: only a value without special characters gets this far
            return ' '.join(items)
        refs = []
        for index, item in enumerate(items):
            key = variable(name, index if isinstance(value, list) else None)
            self.env[key] = item
            refs.append('${' + key + '}')
        if kind == 'command':
            # an empty value leaves no word, so that an optional argument can be empty
            return ' '.join(f'"{ref}"' for ref, item in zip(refs, items) if item or isinstance(value, list))
        if kind in ('single', 'ansi'):
            return "'\"" + ' '.join(refs) + '"' + ("$'" if kind == 'ansi' else "'")
        return ' '.join(refs)

    @staticmethod
    def compared(text, start, end, kind):
        """Is this place an operand of a comparison of numbers in `[[ … ]]`?"""
        after = COMPARED_AFTER.get(kind)
        return bool(after and IN_TEST.search(text, 0, start) and (after.match(text, end) or COMPARED_BEFORE.search(text, 0, start)))

    def read(self, text, kind='command', code=False):
        out, stack, commands, waiting, i = [], [kind], [_Command()], [], 0
        code = code or self.code
        while i < len(text):
            kind, char, here = stack[-1], text[i], commands[-1]
            found = NAME.match(text, i)
            if found and found[1] in self.values:
                is_code = code or kind == 'arithmetic' or any(command.code for command in commands) or self.compared(text, i, found.end(), kind)
                if kind != 'single' and COMPUTED.fullmatch(here.word):
                    self.refuse(found[1], 'arithmetic')
                target = ASSIGNED.match(here.word)
                if target:
                    self.assigned.setdefault(target[1], set()).add(found[1])
                if kind in ('command', 'double', 'document') and i and text[i - 1] == '$' and not isinstance(self.values[found[1]], list) and found[1] != 'q':
                    out.append(self.put(found[1], 'double', is_code)[1:])       # ${name}
                else:
                    out.append(self.put(found[1], kind, is_code))
                here.word += found[0]
                i = found.end()
                continue
            step = 1
            if char == '$' and kind not in ('single', 'ansi', 'literal'):
                used = VARIABLE.match(text, i)          # a variable that an earlier part of the command set from a value
                if used and used[1] in self.assigned:
                    target = ASSIGNED.match(here.word)
                    if target:
                        self.assigned.setdefault(target[1], set()).update(self.assigned[used[1]])
                    if code or kind == 'arithmetic' or any(command.code for command in commands) or self.compared(text, i, used.end(), kind):
                        for name in self.assigned[used[1]]:
                            self.refuse(name, kind)
            if kind == 'single':
                if char == "'":
                    stack.pop()
            elif char == '\\':
                if text.startswith('\\\n', i) and kind == 'command':     # a continued line: no part of a word
                    out.append('\\\n')
                    i += 2
                    continue
                step = 2
            elif kind == 'ansi':
                if char == "'":
                    stack.pop()
            elif kind == 'command' and text.startswith("$'", i):
                stack.append('ansi')
                step = 2
            elif kind == 'command' and not here.word and text.startswith('((', i):
                stack.append('arithmetic')
                step = 2
            elif text.startswith('$((', i):
                stack.append('arithmetic')
                step = 3
            elif kind == 'arithmetic' and text.startswith('))', i):
                stack.pop()
                step = 2
            elif text.startswith('$(', i) or char == '`' and here.end != '`':
                here.word += char
                stack.append('command')
                commands.append(_Command(')' if char == '$' else '`'))
                step = 2 if char == '$' else 1
                out.append(text[i:i + step])
                i += step
                continue
            elif kind == 'double' and char == '"':
                stack.pop()
            elif kind == 'command':
                if char == '"' or char == "'":
                    stack.append('double' if char == '"' else 'single')
                elif here.end and char == here.end:
                    stack.pop()
                    commands.pop()
                    out.append(char)
                    i += 1
                    continue
                elif char == '#' and not here.word:
                    end = text.find('\n', i)
                    step = (end if end >= 0 else len(text)) - i
                    out.append(text[i:i + step])
                    i += step
                    continue
                elif text.startswith('<<<', i):
                    here.finish_word()
                    here.code_next = here.code_next or bool(here.stdin)
                    out.append('<<<')
                    i += 3
                    continue
                elif text.startswith('<<', i):
                    here.finish_word()
                    mark = re.compile(r'<<(-?)[ \t]*((?:\'[^\'\n]*\'|"[^"\n]*"|\\.|[^\s;&|<>()\'"\\])+)').match(text, i)
                    if mark:
                        waiting.append((re.sub(r'[\'"\\]', '', mark[2]), bool(mark[1]), bool(re.search(r'[\'"\\]', mark[2])), here))
                        # what is known of the command by the end of the line decides (`cat <<X | sh` is found by PIPED)
                        out.append(mark[0])
                        i = mark.end()
                        continue
                elif char == '\n' and waiting:
                    marks, waiting = waiting, []
                    is_code = any(command.code or command.stdin for command in commands)
                    here.finish_word()
                    is_code = is_code or here.all or bool(here.stdin)
                    out.append(char)
                    i += 1
                    for word, tabs, quoted, _ in marks:
                        end = i
                        while end < len(text):
                            stop = text.find('\n', end)
                            stop = len(text) if stop < 0 else stop
                            line = text[end:stop]
                            if (line.lstrip('\t') if tabs else line) == word:
                                break
                            end = min(stop + 1, len(text))
                        out.append(self.read(text[i:end], 'literal' if quoted else 'document', code or is_code))
                        i = end
                        stop = text.find('\n', i)
                        stop = len(text) if stop < 0 else stop + 1
                        out.append(text[i:stop])
                        i = stop
                    here.reset()
                    continue
                elif char == '(':
                    here.file_next = False
                    stack.append('command')
                    commands.append(_Command(')'))
                    out.append(char)
                    i += 1
                    continue
                elif char in ' \t':
                    here.finish_word()
                    out.append(char)
                    i += 1
                    continue
                elif char in '<>' or char == '&' and (text[i - 1:i] in ('<', '>') or text.startswith('&>', i)):
                    if char != '&':                     # the next word is a file, unless it is <(…) or a number
                        here.word = '' if here.word.isdigit() else here.word      # 2>
                        here.finish_word()
                        here.file_next = True
                    out.append(char)
                    i += 1
                    continue
                elif char in ';&|\n)':
                    here.finish_word()
                    if not waiting:          # the rest of the line still belongs to the document's command
                        here.reset()
                    out.append(char)
                    i += 1
                    continue
            if kind == 'literal':
                step = 1
                while len(stack) > 1:
                    stack.pop()
            else:
                here.word += text[i:i + step]
            out.append(text[i:i + step])
            i += step
        return ''.join(out)


def variable(name, index=None):
    """The environment variable of a value. A name cannot start with a digit, so items of a list have names of their own."""
    return names.env(f'VALUE_{name}' if index is None else f'VALUE_{index}_{name}')


def command(text, values):
    """(the command to give to the shell, the environment variables it reads). UnsafeValue when a value would be read
    as code. A variable that the command itself names is set too."""
    reader = _Reader(values, code=bool(PIPED.search(text)))
    out = reader.read(text)
    for name, value in values.items():
        if not isinstance(value, list) and variable(name) in text and '\0' not in str(value):
            reader.env[variable(name)] = str(value)
    return out, reader.env


def _texts(job, runners):
    """The commands and the permission rules of a job that these workers use."""
    commands = [(job.get(section) or {}).get('command') for section in ('setup', 'done', 'finish')]
    commands += [r.get('engine_command') or job.get('engine_command') for r in runners if r['engine'] == 'shell']
    rules = [x for field in ('allow', 'write') for x in (job.get('permissions') or {}).get(field, [])] if any(r['engine'] == 'claude' for r in runners) else []
    return list(dict.fromkeys(filter(None, commands))), rules


def needs_quoting(job, definitions, runner):
    """Does a command or rule of this worker take a task's value that is more than plain characters? Versions before
    0.3.0 put values into the text of the command, where such a value could run as code or arrive changed."""
    commands, rules = _texts(job, [runner])
    used = {name for text in [*commands, *rules] for name in NAME.findall(text)} - OWN
    return any(shlex.quote(item) != item for task in definitions for name in used & set(task.get('vars') or {})
               for item in _items(task['vars'][name]))


def check(job, definitions):
    """Refuse a job before it starts when a task's value would be read as code in one of its commands."""
    from .templates import fill
    commands, rules = _texts(job, [r for r in job.get('runners') or [] if not r.get('released')])
    own = {name: name for name in OWN}
    # the values of a glob are file names, which are taken as they are (Queue.values)
    place = (lambda value: value) if 'glob' in job['tasks'] else lambda value: [place(x) for x in value] if isinstance(value, list) else fill(value, own) if isinstance(value, str) else value
    for task in definitions:
        values = {key: place(value) for key, value in (task.get('vars') or {}).items()} | own
        for text in commands:
            command(text, values)
        for text in rules:
            guard(text, values)
