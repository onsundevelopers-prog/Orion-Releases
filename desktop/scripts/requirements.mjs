// Splitting the services' requirements by platform.
//
// The services are one codebase with one `requirements.txt`, and it contains a
// few packages that only exist on Windows (`pycaw`, `comtypes`). The macOS
// runtime used to install the whole file, so a build either failed in pip or
// produced an interpreter that could not import what it had just installed.
//
// Rather than keep two copies of the dependency list that drift apart, the
// Windows-only names live in one reviewable file (`desktop/requirements/
// windows-only.txt`) and are removed when the target is not Windows.

/** The distribution name of a requirement line, e.g. "pillow>=10" -> "pillow". */
export function packageName(line) {
  const text = line.trim();
  if (!text || text.startsWith('#')) return null;
  // Strip an environment marker, extras and any version specifier.
  const withoutMarker = text.split(';')[0].trim();
  const match = withoutMarker.match(/^([A-Za-z0-9][A-Za-z0-9._-]*)/);
  return match ? match[1].toLowerCase().replace(/_/g, '-') : null;
}

/** Names listed in the Windows-only file, one per line. */
export function readExclusions(text) {
  return text
    .split(/\r?\n/)
    .map(packageName)
    .filter(Boolean);
}

/**
 * The requirement lines to install, given the names this platform must skip.
 *
 * Everything is kept, comments and options included, except lines whose
 * distribution is in `excluded` — which the caller leaves empty on Windows.
 */
export function splitRequirements(text, excluded) {
  const skip = new Set((excluded || []).map((name) => name.toLowerCase().replace(/_/g, '-')));
  const install = [];
  const skipped = [];

  for (const line of text.split(/\r?\n/)) {
    const name = packageName(line);
    if (name && skip.has(name)) {
      skipped.push(name);
      continue;
    }
    install.push(line);
  }

  return { install, skipped };
}
