import { ApiClient } from "./api.js";
import { ToastManager } from "./toast.js";

class BlinkBridgeApp {
    constructor() {
        this.toast = new ToastManager(document.getElementById("toastStack"));
        this.api = new ApiClient(this.toast);
        this.activeView = "dashboard";
        this.lastSeenErrorId = 0;
        this.latestStatus = null;
        this.imageCacheBust = Date.now();
        this.jsonModal = null;
    }

    async init() {
        const modalEl = document.getElementById("jsonInspectorModal");
        if (window.bootstrap && modalEl) {
            this.jsonModal = new window.bootstrap.Modal(modalEl);
        }

        this.bindEvents();
        await Promise.allSettled([this.refreshConfig(), this.refreshStatus({ initial: true })]);
        window.setInterval(() => {
            this.refreshStatus({ suppressToast: true }).catch(() => {});
        }, 5000);
    }

    bindEvents() {
        document.getElementById("navDashboardBtn").addEventListener("click", () => this.switchView("dashboard"));
        document.getElementById("navSettingsBtn").addEventListener("click", () => this.switchView("settings"));
        document.getElementById("emptyGoSettingsBtn").addEventListener("click", () => this.switchView("settings"));

        document.getElementById("openGlobalDebugBtn").addEventListener("click", () => {
            const raw = this.latestStatus ? this.latestStatus.raw_json : "{}";
            this.openJsonModal("Global System Data", raw);
        });

        document.getElementById("toggleArmBtn").addEventListener("click", async (event) => {
            const btn = event.currentTarget;
            if (!this.latestStatus) return;
            const nextArm = !this.latestStatus.armed;
            btn.disabled = true;
            try {
                const updated = await this.api.setArmed(nextArm);
                this.renderStatus(updated);
                this.toast.showSuccess(`System ${nextArm ? "armed" : "disarmed"}.`);
            } finally {
                btn.disabled = false;
            }
        });

        document.getElementById("twoFaForm").addEventListener("submit", async (event) => {
            event.preventDefault();
            const input = document.getElementById("twoFaCodeInput");
            const submitBtn = document.getElementById("twoFaSubmitBtn");
            const code = input.value.trim();
            if (!code) return;

            submitBtn.disabled = true;
            try {
                const updated = await this.api.verify2FA(code);
                input.value = "";
                this.imageCacheBust = Date.now();
                this.renderStatus(updated);
                this.toast.showSuccess("2FA verified and connected.");
            } finally {
                submitBtn.disabled = false;
            }
        });

        document.getElementById("settingsForm").addEventListener("submit", async (event) => {
            event.preventDefault();
            const saveBtn = document.getElementById("saveSettingsBtn");
            const payload = {
                mqtt_broker: document.getElementById("mqttBrokerInput").value.trim(),
                mqtt_port: Number(document.getElementById("mqttPortInput").value) || 1883,
                mqtt_username: document.getElementById("mqttUserInput").value.trim(),
                mqtt_password: document.getElementById("mqttPassInput").value,
                blink_email: document.getElementById("blinkEmailInput").value.trim(),
                blink_password: document.getElementById("blinkPassInput").value,
                poll_interval: Number(document.getElementById("pollIntervalInput").value) || 3600,
            };

            saveBtn.disabled = true;
            try {
                const res = await this.api.saveConfig(payload);
                this.populateConfigForm(res.config);
                this.renderStatus(res.status);
                this.toast.showSuccess("Settings saved. Reconnecting services…");
                this.switchView("dashboard");
            } finally {
                saveBtn.disabled = false;
            }
        });
    }

    switchView(viewName) {
        this.activeView = viewName;
        const isDashboard = viewName === "dashboard";
        document.getElementById("dashboardView").classList.toggle("d-none", !isDashboard);
        document.getElementById("settingsView").classList.toggle("d-none", isDashboard);

        const dashBtn = document.getElementById("navDashboardBtn");
        const cfgBtn = document.getElementById("navSettingsBtn");
        dashBtn.className = isDashboard ? "btn btn-sm btn-primary" : "btn btn-sm btn-outline-secondary";
        cfgBtn.className = !isDashboard ? "btn btn-sm btn-primary" : "btn btn-sm btn-outline-secondary";
    }

    openJsonModal(title, rawJson) {
        document.getElementById("jsonModalTitle").textContent = title;
        document.getElementById("jsonModalCode").textContent = rawJson || "{}";
        if (this.jsonModal) {
            this.jsonModal.show();
        }
    }

    async refreshConfig() {
        const cfg = await this.api.getConfig();
        this.populateConfigForm(cfg);
    }

    populateConfigForm(cfg) {
        document.getElementById("mqttBrokerInput").value = cfg.mqtt_broker || "";
        document.getElementById("mqttPortInput").value = cfg.mqtt_port || 1883;
        document.getElementById("mqttUserInput").value = cfg.mqtt_username || "";
        document.getElementById("mqttPassInput").value = "";
        document.getElementById("mqttPassInput").placeholder = cfg.has_mqtt_password
            ? "Saved (leave blank to keep)"
            : "Optional";

        document.getElementById("blinkEmailInput").value = cfg.blink_email || "";
        document.getElementById("blinkPassInput").value = "";
        document.getElementById("blinkPassInput").placeholder = cfg.has_blink_password
            ? "Saved (leave blank to keep)"
            : "Required";

        document.getElementById("pollIntervalInput").value = cfg.poll_interval || 3600;
    }

    async refreshStatus({ initial = false, suppressToast = false } = {}) {
        const status = await this.api.getStatus({ suppressToast });
        if (initial && status.state === "CONFIG_REQUIRED") {
            this.switchView("settings");
        }
        if (status.error_id && status.error_id > this.lastSeenErrorId) {
            if (!initial || status.state === "ERROR") {
                if (status.last_error) {
                    this.toast.showError(status.last_error);
                }
            }
            this.lastSeenErrorId = status.error_id;
        }
        this.renderStatus(status);
    }

    renderStatus(status) {
        const prevUpdatedAt = this.latestStatus ? this.latestStatus.updated_at : null;
        this.latestStatus = status;
        if (prevUpdatedAt !== status.updated_at) {
            this.imageCacheBust = Date.now();
        }

        const stateBadge = document.getElementById("systemStateBadge");
        stateBadge.textContent = status.state;
        const badgeVariant =
            status.state === "CONNECTED"
                ? "text-bg-success"
                : status.state === "WAITING_2FA"
                  ? "text-bg-warning"
                  : status.state === "STARTING"
                    ? "text-bg-secondary"
                    : "text-bg-danger";
        stateBadge.className = `badge ${badgeVariant}`;

        const mqttBadge = document.getElementById("mqttStateBadge");
        mqttBadge.textContent = status.mqtt_connected ? "MQTT: Online" : "MQTT: Offline";
        mqttBadge.className = status.mqtt_connected
            ? "badge text-bg-success-subtle border border-success-subtle text-success-emphasis"
            : "badge text-bg-light border text-secondary";

        document.getElementById("twoFaPanel").classList.toggle("d-none", status.state !== "WAITING_2FA");

        const armedText = document.getElementById("armedStatusText");
        armedText.textContent = status.status_str || "Unknown";
        armedText.className = `fs-5 fw-semibold ${status.armed ? "text-danger" : "text-success"}`;

        const armBtn = document.getElementById("toggleArmBtn");
        armBtn.disabled = status.state !== "CONNECTED";
        armBtn.textContent = status.armed ? "Disarm System" : "Arm System";
        armBtn.className = status.armed ? "btn btn-sm btn-success" : "btn btn-sm btn-danger";

        const cameras = Array.isArray(status.cameras) ? status.cameras : [];
        const emptyNotice = document.getElementById("emptyStateNotice");
        const emptyMsg = document.getElementById("emptyStateMessage");

        if (status.state !== "CONNECTED" || cameras.length === 0) {
            emptyNotice.classList.remove("d-none");
            emptyMsg.textContent =
                status.state === "CONFIG_REQUIRED"
                    ? "Blink credentials are required. Open Settings to connect your account."
                    : status.state === "CONNECTED"
                      ? "Connected to Blink, but no cameras were reported."
                      : `System status: ${status.state}`;
        } else {
            emptyNotice.classList.add("d-none");
        }

        this.renderCameraGrid(cameras);
    }

    renderCameraGrid(cameras) {
        const grid = document.getElementById("cameraGrid");
        grid.replaceChildren();

        for (const cam of cameras) {
            const col = document.createElement("div");
            col.className = "col-12 col-sm-6 col-lg-4";

            const card = document.createElement("div");
            card.className = `bridge-panel card h-100 ${cam.online ? "" : "offline-cam"}`;

            const header = document.createElement("div");
            header.className = `card-header py-2 d-flex justify-content-between align-items-center ${
                cam.online ? "bg-white" : "bg-secondary text-white"
            }`;

            const titleWrap = document.createElement("div");
            titleWrap.className = "d-flex align-items-center gap-2";

            const nameEl = document.createElement("span");
            nameEl.className = "fw-semibold small";
            nameEl.textContent = cam.name;

            const infoBtn = document.createElement("button");
            infoBtn.type = "button";
            infoBtn.className = `btn btn-link btn-sm p-0 text-decoration-none ${
                cam.online ? "text-secondary" : "text-white"
            }`;
            infoBtn.textContent = "ⓘ";
            infoBtn.title = "Inspect camera JSON";
            infoBtn.addEventListener("click", () => {
                this.openJsonModal(`${cam.name} — Raw Details`, cam.raw_json);
            });

            titleWrap.appendChild(nameEl);
            titleWrap.appendChild(infoBtn);

            header.appendChild(titleWrap);

            const hasTemperature = typeof cam.temperature === "number" && Number.isFinite(cam.temperature);
            if (!cam.online || hasTemperature) {
                const badge = document.createElement("span");
                badge.className = cam.online ? "badge text-bg-light border text-dark" : "badge text-bg-dark";
                badge.textContent = cam.online ? `${cam.temperature}°C` : "OFFLINE";
                header.appendChild(badge);
            }

            const body = document.createElement("div");
            body.className = "card-body p-2 d-flex flex-column justify-content-between";

            const previewBox = document.createElement("div");
            previewBox.className = "camera-preview-box rounded mb-2 d-flex align-items-center justify-content-center";

            const img = document.createElement("img");
            img.src = `/images/${encodeURIComponent(cam.id)}.jpg?t=${this.imageCacheBust}`;
            img.alt = `${cam.name} snapshot`;
            img.className = `camera-preview-img rounded${cam.online ? "" : " camera-preview-img-offline"}`;

            const fallbackText = document.createElement("span");
            fallbackText.className = cam.online
                ? "text-secondary small d-none"
                : "camera-offline-subtext small d-none";
            fallbackText.textContent = "No cached snapshot yet";

            img.addEventListener("error", () => {
                img.classList.add("d-none");
                fallbackText.classList.remove("d-none");
            });

            previewBox.appendChild(img);

            if (cam.online) {
                previewBox.appendChild(fallbackText);
            } else {
                const offlineOverlay = document.createElement("div");
                offlineOverlay.className = "camera-offline-overlay";

                const offlineBadge = document.createElement("span");
                offlineBadge.className = "camera-offline-badge";
                offlineBadge.textContent = "OFFLINE";

                offlineOverlay.appendChild(offlineBadge);
                offlineOverlay.appendChild(fallbackText);
                previewBox.appendChild(offlineOverlay);
            }

            const snapBtn = document.createElement("button");
            snapBtn.type = "button";
            snapBtn.className = "btn btn-outline-primary btn-sm w-100";
            snapBtn.disabled = !cam.online;
            snapBtn.textContent = "📸 Take New Picture";
            snapBtn.addEventListener("click", async () => {
                snapBtn.disabled = true;
                snapBtn.textContent = "⏳ Capturing…";
                try {
                    const res = await this.api.snapCamera(cam.id);
                    this.imageCacheBust = Date.now();
                    this.renderStatus(res.status);
                    this.toast.showSuccess(`Updated snapshot for ${cam.name}.`);
                } catch {
                    snapBtn.disabled = !cam.online;
                    snapBtn.textContent = "📸 Take New Picture";
                }
            });

            body.appendChild(previewBox);
            body.appendChild(snapBtn);

            card.appendChild(header);
            card.appendChild(body);
            col.appendChild(card);
            grid.appendChild(col);
        }
    }
}

document.addEventListener("DOMContentLoaded", () => {
    const app = new BlinkBridgeApp();
    app.init();
});
