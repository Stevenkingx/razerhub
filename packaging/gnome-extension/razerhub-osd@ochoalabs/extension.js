// While RazerHub's OSD is active it creates $XDG_RUNTIME_DIR/razerhub-osd.active;
// during that time GNOME Shell's own volume/mic popups are skipped.
import GLib from 'gi://GLib';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

const FLAG = GLib.build_filenamev([GLib.get_user_runtime_dir(), 'razerhub-osd.active']);

function isAudioIcon(icon) {
    const name = icon?.get_names?.()?.[0] ?? icon?.to_string?.() ?? '';
    return name.startsWith('audio-volume') || name.startsWith('microphone-sensitivity') ||
        name.startsWith('audio-input-microphone');
}

export default class RazerHubOsd extends Extension {
    enable() {
        const manager = Main.osdWindowManager;
        this._original = manager.show;
        const original = this._original;
        manager.show = function (...args) {
            const icon = args.length > 3 ? args[1] : args[0];
            if (isAudioIcon(icon) && GLib.file_test(FLAG, GLib.FileTest.EXISTS))
                return;
            return original.apply(this, args);
        };
    }

    disable() {
        if (this._original)
            Main.osdWindowManager.show = this._original;
        this._original = null;
    }
}
