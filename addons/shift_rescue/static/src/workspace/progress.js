import { Component, onWillDestroy, useState } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { duration, secondsSince } from "./times";

const SLOW_START = 20; // Seconds before a waiting search deserves an explanation.

/** What the background search is doing, with the time it has taken so far. */
export class RescueProgress extends Component {
    static template = "shift_rescue.Progress";
    static props = { run: Object };

    setup() {
        // The server stamped the request. Ignore it when this clock is clearly off.
        const passed = secondsSince(this.props.run.captured_at);
        const start = Date.now() - 1000 * (passed > 0 && passed < 3600 ? passed : 0);
        this.time = useState({ seconds: Math.max(0, passed < 3600 ? passed : 0) });
        const timer = setInterval(() => {
            this.time.seconds = Math.round((Date.now() - start) / 1000);
        }, 1000);
        onWillDestroy(() => clearInterval(timer));
    }

    get elapsed() {
        const { seconds } = this.time;
        return seconds < 60 ? _t("%s s", seconds) : duration(seconds / 60);
    }

    get title() {
        const { run } = this.props;
        if (run.status === "queued") {
            return _t("Waiting for the search to start.");
        }
        return _t("Searching for plans with up to %s changes.", run.limits.at(-1));
    }

    get note() {
        const { run } = this.props;
        const { seconds } = this.time;
        if (run.status === "queued") {
            return seconds > SLOW_START
                ? _t(
                      "The server has not started it yet. If this lasts, ask your administrator to check the scheduled actions."
                  )
                : "";
        }
        return seconds > run.time_limit + SLOW_START
            ? _t("This takes longer than expected. The server may be busy.")
            : _t("The search stops after %s s at the latest.", run.time_limit);
    }
}
