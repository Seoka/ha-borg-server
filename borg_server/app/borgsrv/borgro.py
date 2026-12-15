# SPDX-License-Identifier: GPL-3.0-or-later
"""borg-Befehle, die das Repo nur lesen, ohne Sperre und ohne je zu „reparieren“.

``borg … --bypass-lock`` öffnet das Repo ohne Sperre, würde aber bei einem gerade
laufenden Commit eines anderen Schreibers den Index aus den Segmenten neu
aufbauen und dabei dessen unfertige Segmente löschen. Dieser Aufruf ersetzt
das Repository-Objekt von borg durch die schreibgeschützte ``ReadView`` des
Wächters, die in diesem Fall wartet und neu liest.

Aufruf (als borg): ``python3 -m borgsrv.borgro export-tar REPO::ARCHIV -``
bzw. ``extract REPO::ARCHIV``; ``--bypass-lock`` wird ergänzt.
"""

import sys

from .i18n import tr

READ_ONLY = ("export-tar", "extract", "list", "info")


def _patch():
    import borg.archiver

    from .readview import ReadView

    class _ReadOnly(ReadView):
        def open(self, *a, **kw):
            super().open(*a, **kw)
            self.load()

    borg.archiver.Repository = _ReadOnly


def argv(args):
    """Befehlszeile für borg: nur lesende Befehle, immer ohne Sperre."""
    if not args or args[0] not in READ_ONLY:
        raise SystemExit(tr("borgro: nur {commands}", commands=', '.join(READ_ONLY)))
    return ["borg", args[0], "--bypass-lock", *args[1:]]


def main(args=None):
    args = sys.argv[1:] if args is None else args
    sys.argv = argv(args)
    _patch()
    import borg.archiver

    return borg.archiver.main()


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
