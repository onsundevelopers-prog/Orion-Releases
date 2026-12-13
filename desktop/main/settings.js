'use strict';

const fs = require('node:fs');
const path = require('node:path');
const { app } = require('electron');

const DEFAULTS = Object.freeze({
  onboardingComplete: false,
  onboardingStep: 0,
  startAtLogin: false,
  startBackendOnLaunch: true,
  orbPosition: null,
  orbVisible: true,
  reduceMotion: false,
  persona: 'alfred',
});

/**
 * Small JSON-backed settings store.
 *
 * Writes go to a temporary file and are renamed into place so a crash midway
 * cannot leave a half-written settings file behind. Reads tolerate a corrupt
 * file by falling back to defaults rather than refusing to start.
 */
class Settings {
  constructor() {
    this.file = path.join(app.getPath('userData'), 'settings.json');
    this.values = { ...DEFAULTS };
    this.listeners = new Set();
    this.writeTimer = null;
    this.load();
  }

  load() {
    try {
      const raw = fs.readFileSync(this.file, 'utf8');
      const parsed = JSON.parse(raw);
      if (parsed && typeof parsed === 'object') {
        this.values = { ...DEFAULTS, ...parsed };
      }
    } catch (error) {
      if (error.code !== 'ENOENT') {
        console.error('Orion: could not read settings, using defaults.', error.message);
      }
    }
  }

  all() {
    return { ...this.values };
  }

  get(key) {
    return this.values[key];
  }

  set(patch) {
    const accepted = {};
    for (const [key, value] of Object.entries(patch || {})) {
      if (!(key in DEFAULTS)) continue;
      if (JSON.stringify(this.values[key]) === JSON.stringify(value)) continue;
      this.values[key] = value;
      accepted[key] = value;
    }
    if (Object.keys(accepted).length === 0) return this.all();
    this.scheduleWrite();
    for (const listener of this.listeners) listener(accepted, this.all());
    return this.all();
  }

  scheduleWrite() {
    if (this.writeTimer) clearTimeout(this.writeTimer);
    this.writeTimer = setTimeout(() => this.flush(), 250);
  }

  flush() {
    if (this.writeTimer) {
      clearTimeout(this.writeTimer);
      this.writeTimer = null;
    }
    const temp = `${this.file}.tmp`;
    try {
      fs.mkdirSync(path.dirname(this.file), { recursive: true });
      fs.writeFileSync(temp, JSON.stringify(this.values, null, 2), 'utf8');
      fs.renameSync(temp, this.file);
    } catch (error) {
      console.error('Orion: could not save settings.', error.message);
      try {
        fs.rmSync(temp, { force: true });
      } catch {
        /* nothing else to do */
      }
    }
  }

  onChange(listener) {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }
}

module.exports = { Settings, DEFAULTS };
