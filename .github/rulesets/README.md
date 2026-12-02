# Git-Flow: Rulesets und Prüfung

Branches: `main` (Releases), `develop` (Entwicklung), `feature/*`, `release/*`,
`hotfix/*`. Dazu zwei technische Ausnahmen: `claude/*` (Claude-Sitzungen
können nur unter diesem Namen pushen) und `dependabot/*` (Dependabot).

## Einspielen

GitHub → Repo → Settings → Rules → Rulesets → **New ruleset → Import a
ruleset**, jede Datei einzeln:

| Datei | Wirkung |
|---|---|
| `01-branchnamen.json` | Neue Branches nur mit erlaubtem Namen (Regel „Restrict creations“ auf alle Branches außer den erlaubten). Bestehende Branches (z. B. `v0.5.0`) bleiben, nur neue werden verhindert. |
| `02-main.json` | `main`: nicht löschen, kein Force-Push, nur per PR, nur Merge-Commit, Kommentare aufgelöst, CI (`lint`, `test`) und `Git-Flow prüfen` grün. |
| `03-develop.json` | Dasselbe für `develop`; zusätzlich muss ein PR-Branch vor dem Merge auf dem Stand von develop sein, und beim Anlegen von develop gelten die Checks nicht. Deploy-Keys dürfen direkt pushen (nur für den automatischen Merge main → develop, siehe unten). |

**Ausnahme für Martin:** In allen drei Rulesets steht Martins Account (`Seoka`) als Ausnahme mit „Always allow“ (Martins Entscheidung vom 02.12.2026). Damit kann er direkt nach main und develop pushen, Checks übergehen und Branches mit beliebigem Namen anlegen. Weil Claude-Sitzungen mit Martins Account arbeiten, gilt das technisch auch für sie.

> [!IMPORTANT]
> **Diese Ausnahme ist nur ein Notausgang.** Sie wird ausschließlich genutzt, um Probleme zu beheben, die anders nicht lösbar sind (z. B. ein kaputter Pflicht-Check, der jeden PR blockiert). Regulär geht jede Änderung über einen PR mit grünen Checks, für Martin genauso wie für Claude. Claude pusht nie direkt nach main oder develop, hält sich an die Branchnamen und mergt nach main nur nach Martins ausdrücklichem Ja. Wird die Ausnahme doch einmal gebraucht, wird vorher gesagt, warum, und danach festgehalten, was gemacht wurde.

Die Pflicht-Checks laufen trotzdem bei jedem PR und zeigen Verstöße an.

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
| `release/*` landet in main **und** develop | nein | `sync-develop.yaml`: Nach jedem grünen CI-Lauf auf main wird genau dieser Stand per Merge-Commit direkt nach develop gepusht (ohne PR). Bei einem Konflikt wird nichts erzwungen: Der Lauf schlägt fehl und legt ein Issue an. Gilt auch für `hotfix/*`. |

## Automatischer Merge main → develop einrichten (einmalig)

Der Push nach develop läuft über einen **Deploy-Key**. Der kann nur dieses
Repo per git lesen und schreiben, hat keinen API-Zugriff und kann keine
Einstellungen ändern. Im develop-Ruleset ist er neben Martin die einzige
Ausnahme, in main gibt es für ihn keine.

Das Schlüsselpaar `borg-server-sync-develop` ist schon erzeugt
(Fingerabdruck `SHA256:BQEE4sLGbJfWtM0Fddv74sytaYy782/HMDCoaPSQkfc`). Der
öffentliche Teil:

```
ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAOUioQHHJ+0FWiZCNotAhg1TijBzt393KtNKeFIU4H+ borg-server-sync-develop
```

1. Settings → Deploy keys → **Add deploy key**: Titel `sync-develop`, Inhalt
   wie oben, **Allow write access** anhaken.
2. Settings → Secrets and variables → Actions → **New repository secret**:
   Name `SYNC_DEPLOY_KEY`, Inhalt der privaten Schlüsseldatei. Danach die
   private Datei löschen; sie wird nirgends sonst gebraucht.
3. Settings → Rules → Rulesets → „Git-Flow: develop nur per PR“ →
   Bypass list → **Add bypass** → **Deploy keys** (Modus „Exempt“). Beim
   Neu-Import von `03-develop.json` ist das schon eingetragen.

Neuer Schlüssel (z. B. wenn er verloren ging):
`ssh-keygen -t ed25519 -N '' -C borg-server-sync-develop -f sync_key`, dann
Schritte 1 und 2 wiederholen und den alten Deploy-Key löschen.

**Grenze:** Eine Ruleset-Ausnahme lässt sich nicht auf „nur main mergen“
einschränken. Wer den privaten Schlüssel hat, könnte beliebige Commits nach
develop pushen (nach main nicht). Deshalb liegt er nur im Actions-Secret,
nur `sync-develop.yaml` benutzt ihn, und `develop-guard.yaml` prüft jeden
Push auf develop: erlaubt sind nur Merge-Commits gemergter PRs und reine
Merges von main (zweiter Elternteil steht in main, Inhalt genau gleich dem,
was `git merge-tree` erzeugt). Alles andere, auch ein erzwungener Push,
lässt den Lauf rot werden und legt ein Issue an. Dann den Deploy-Key
entfernen und develop prüfen.

Der Workflow greift erst, wenn `sync-develop.yaml` in main steht (GitHub
startet `workflow_run` nur aus dem Standard-Branch), also ab dem nächsten
Release.
