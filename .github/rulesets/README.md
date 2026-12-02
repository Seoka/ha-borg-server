# Git-Flow: Rulesets und Prüfung

Branches: `main` (Releases), `develop` (Entwicklung), `feature/*`, `release/*`,
`hotfix/*`. Dazu zwei technische Ausnahmen: `claude/*` (Claude-Sitzungen
können nur unter diesem Namen pushen) und `dependabot/*` (Dependabot).

## Einspielen

GitHub → Repo → Settings → Rules → Rulesets → **New ruleset → Import a
ruleset**, jede Datei einzeln:

| Datei | Wirkung |
|---|---|
| `01-branchnamen.json` | Neue Branches nur mit erlaubtem Namen (Regel „Restrict creations“ auf alle Branches außer den erlaubten). Keine Ausnahme, gilt auch für den Admin. Bestehende Branches (z. B. `v0.5.0`) bleiben, nur neue werden verhindert. |
| `02-main.json` | `main`: nicht löschen, kein Force-Push, nur per PR, nur Merge-Commit, Kommentare aufgelöst, CI (`lint`, `test`) und `Git-Flow prüfen` grün. Keine Ausnahme. |
| `03-develop.json` | Dasselbe für `develop`. |

Reihenfolge: zuerst den Workflow `gitflow.yaml` nach `develop` bringen (damit
der Check `Git-Flow prüfen` existiert), dann die Rulesets einspielen.

## Freigabe durch Martin

Die PRs von Claude laufen unter Martins Account. GitHub lässt niemanden den
eigenen PR approven. Eine Pflicht-Review (1 Approval) würde Martin also selbst
blockieren. Darum steht die Zahl der Approvals auf 0: Der Merge-Klick von
Martin **ist** die Freigabe. Grenze: GitHub kann nicht unterscheiden, ob Martin
klickt oder Claude mit seinem Zugang über die API mergt. Das sichert die
Arbeitsregel ab (Claude mergt nur nach Martins ausdrücklicher Freigabe im
Chat), nicht das Ruleset.

## Was Rulesets nicht können, und der Ersatz

| Wunsch | Ruleset? | Ersatz |
|---|---|---|
| Nur erlaubte Branchnamen | ja (Restrict creations) | – |
| main/develop nur per PR | ja | – |
| Nach main nur aus `release/*`/`hotfix/*` | nein | `gitflow.yaml` (Pflicht-Check) |
| Nach develop nur aus `feature/*`, `release/*`, `hotfix/*` | nein | `gitflow.yaml` |
| `release/*` zweigt von develop ab, `feature/*` von develop oder feature | nein | `gitflow.yaml` prüft beim PR, dass der Branch keine Commits enthält, die nur in main stehen. Nicht erkennbar: ein `release/*` von einem `feature/*` statt direkt von develop. |
| `release/*` landet in main **und** develop | nein | `gitflow.yaml` legt nach dem Merge nach main einen PR nach develop an (oder ein Issue, falls der Branch schon gelöscht ist). Gilt auch für `hotfix/*`. |

Für den automatischen PR muss unter Settings → Actions → General „Allow
GitHub Actions to create and approve pull requests“ an sein; sonst entsteht
ein Issue. Von Actions angelegte PRs starten die CI nicht von selbst:
einmal schließen und wieder öffnen.
