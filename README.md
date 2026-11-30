# Orion Releases

Published Windows installers for **Orion PQC Core**. The source code is private and does not live here; this repository holds only the finished installers.

## Download

Latest build: https://github.com/onsundevelopers-prog/Orion-Releases/releases/latest/download/OrionSetup.zip

That address is permanent: every new release replaces the file behind it, so a link to it never breaks.

1. Download `OrionSetup.zip` and extract it.
2. Run `OrionSetup.exe`.
3. **The build is unsigned**, so Windows SmartScreen will warn on first run. Choose “More info” then “Run anyway” if you trust the build.

## What the installer does

- Bundles a Python runtime, so Python and a terminal are not needed.
- Installs to `%LOCALAPPDATA%` with Start-menu and desktop shortcuts.
- Shortcuts start the HUD; **Stop Orion** shuts the background services down.
- Voice models are downloaded on first use, so the first voice interaction needs a network connection.
- Logs and model caches stay in `%LOCALAPPDATA%\Orion` and survive an uninstall.

## Licence

No licence is granted yet beyond installing the software for evaluation. Distribution and commercial use are not permitted without written permission.
