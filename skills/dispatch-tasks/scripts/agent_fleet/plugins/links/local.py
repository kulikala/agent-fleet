"""No link: the place is opened on the machine itself. An entry `{provider: local, root: <place>}` keeps the places
below that root from getting a link of a later, wider entry."""
from . import Provider


class Local(Provider):
    name = 'local'

    def link(self, place, setting):
        return None
