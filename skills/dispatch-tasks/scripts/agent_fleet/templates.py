"""Filling `{name}` in the texts of a job definition. Shell commands: shellvalues."""
import re


def fill(text, values):
    """Replace {name} in a text with its value. A name that has no value, and the braces of shell and JSON, stay.
    A list value becomes one line per item when {name} is alone at the end of a line (after blanks and a bullet mark
    only); inside a sentence the items are joined with the list comma."""
    def lines(m):
        value = values.get(m[2])
        return '\n'.join(f'{m[1]}{item}' for item in value) if isinstance(value, list) else m[0]
    text = re.sub(r'^([ \t]*(?:[-*+][ \t]+)?)\{([A-Za-z_][A-Za-z_0-9]*)\}[ \t]*$', lines, text, flags=re.M)

    def one(m):
        if m[1] not in values:
            return m[0]
        value = values[m[1]]
        if isinstance(value, list):
            return ', '.join(map(str, value))
        return str(value)
    return re.sub(r'\{([A-Za-z_][A-Za-z_0-9]*)\}', one, text)
