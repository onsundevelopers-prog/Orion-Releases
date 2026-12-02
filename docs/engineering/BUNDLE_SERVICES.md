# Getting the three service modules into the installer

Status: **implemented** on `fix/packaging-requires-services`. Packaging fails on
purpose (`desktop/scripts/check-bundle.mjs`) until the staging described below is
in place, because the alternative was an installer that installs an app which
cannot start anything.

## What the installer has to contain

`desktop/package.json` copies these out of the repository root into
`Resources/app` (and `hud/` into `Resources/app/hud`), and
`desktop/main/backend.js` starts the three scripts in this order:

| File | Size in `Jackal447/Orion-PQC-Core` |
|---|---|
| `substation_plc.py` | 5,356 bytes |
| `orion_pqc_server.py` | 50,701 bytes |
| `alfred_voice.py` | 26,065 bytes |
| `orion_hud.html` | 33,223 bytes |
| `hud/` | directory |

Checked against the private repository's `main` tree, 2 December 2026. All five
exist there. None of them exist here, which is why the `.dmg` and the `.exe`
both ship an app with no services.

`Package.json` also copies `orion_radar.html`, `Modelfile`, `requirements.txt`
and `voices.json` when present. `voices.json` there is 30,789,387 bytes.

`requirements.txt` is now **required**: packaging stops if it is absent, and
`desktop/scripts/fetch-runtime.mjs` installs that file into the bundled
interpreter instead of a five-package guess. The guess is what produced an
installer whose services died on `ImportError` while the app reported a port
timeout.

The list is split per platform without being copied: `requirements.txt` stays the
single source, `desktop/requirements/windows-only.txt` names the packages that
only exist on Windows (`comtypes`, `pycaw`), and `fetch-runtime.mjs` installs a
filtered copy everywhere else (`desktop/scripts/requirements.mjs`). Two full
lists would drift; an exclusion list cannot.

## Option 1 — move the services into this repository

Copy the three scripts, the HUD and its assets here, and make this repository
the place they are edited.

- The build becomes self-contained: `npm run dist:mac:arm64` has everything it
  needs in the checkout, with no credential and no second repository.
- One tree to archive, tag and reproduce; no question about which revision of
  the services went into which installer.
- **This repository is public** (`onsundevelopers-prog/Orion-Releases`, visibility
  `public`) and its own description reads "Published Windows installers for
  Orion PQC Core. Source stays private." Moving the services here publishes
  them: `orion_pqc_server.py` is 50 KB of the product's core. That is a
  business decision, not a packaging one, and it contradicts the current
  description.
- It also bloats a repository whose job is to hold installers (`voices.json` is
  ~30 MB on its own), and every service fix would have to be made twice unless
  development moves here too.

## Option 2 — stage the services from the private repository in CI

Keep `Jackal447/Orion-PQC-Core` as the single source of truth and check the
needed files out into the packaging checkout before electron-builder runs.

- Source stays private; this repository stays a release repository.
- One source of truth: a service fix ships in the next installer with no copy
  to keep in step.
- The build now depends on a credential and on another repository being
  reachable. That is the cost: a deploy key or fine-grained token with
  read-only contents access to `Orion-PQC-Core`, stored as a repository secret,
  and pinned to a tag or commit so a build is reproducible and an unrelated
  push cannot change what an old tag produces.
- The Windows path is unaffected: `windows-installer.yml` in the private
  repository already builds from a full checkout.

## Recommendation

Option 2, pinned. **Implemented** in `.github/workflows/desktop-app.yml`: the
"Stage the services, HUD and requirements" step checks the private core out at
`vars.ORION_CORE_REF` and copies the artefacts where electron-builder looks.

It needs two repository settings, both required — there is no default:

| Name | Kind | What it is |
|---|---|---|
| `ORION_CORE_TOKEN` | secret | Read-only contents access to `Jackal447/Orion-PQC-Core` (fine-grained token or deploy key) |
| `ORION_CORE_REF` | variable | Tag or commit of the private core to ship. Required: the workflow stops if it is unset |

The step fails with an actionable message when either setting is absent rather
than letting `checkout` fail with an auth error or silently building `main`.

The reason is not convenience. This repository is public and says the source
stays private; Option 1 silently reverses that, and no packaging improvement is
worth publishing the core by accident. Option 2 keeps the two repositories
doing the jobs their descriptions already claim.

Concretely:

1. Create a fine-grained personal access token, or a deploy key, with
   **read-only contents** access to `Jackal447/Orion-PQC-Core` only, and store
   it as the repository secret `ORION_CORE_TOKEN`. Set the repository variable
   `ORION_CORE_REF` to the tag or commit to ship.
2. The three staging steps in `desktop-app.yml` do the guard, the checkout and
   the copy. Read them there: this memo deliberately does not reproduce them,
   because the version that did had already drifted from the workflow.

   `voices.json` is not staged: no file in the core references that name, and it
   is 30 MB. The clips the voice service uses live in `voices/` (four .wav files,
   about 1.4 MB), which `package.json` does not copy today and `check-bundle.mjs`
   therefore does not require. If the voice service fails at runtime, the app now
   reports its exit code and the end of its `.err.log`.
3. Keep `check-bundle.mjs` where it is. It is the gate that turns a botched
   staging step into a red build instead of a silent, broken installer, and it
   runs on every packaging path (`prepack:dir`, `predist:win`, `dist:mac`,
   `dist:linux`).
4. On the first tag after this lands, confirm the CI step "Verify each disk
   image contains a working interpreter" runs `python3 --version` from inside
   the mounted `.dmg`. That step is what closes BUG-007 for good; it has not
   run yet, because no tag has been pushed since it was added.

If the owner decides the services should live here after all, the same
`check-bundle.mjs` gate still applies and nothing else in this document
changes — but the repository description and its visibility have to be updated
in the same commit that makes them public.
