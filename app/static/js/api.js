export class ApiClient {
    constructor(toastManager) {
        this.toast = toastManager;
    }

    async request(path, { method = "GET", body = undefined, suppressToast = false } = {}) {
        const fetchOptions = {
            method,
            headers: {},
        };

        if (body !== undefined) {
            fetchOptions.headers["Content-Type"] = "application/json";
            fetchOptions.body = JSON.stringify(body);
        }

        let response;
        try {
            response = await fetch(path, fetchOptions);
        } catch (networkErr) {
            const detail = `Network request failed (${path}): ${networkErr.message || networkErr}`;
            if (!suppressToast) {
                this.toast.showError(detail);
            }
            throw new Error(detail);
        }

        let payload = null;
        try {
            payload = await response.json();
        } catch {
            payload = null;
        }

        if (!response.ok) {
            const detail =
                (payload && (payload.detail || payload.message)) ||
                `Request failed with HTTP ${response.status}`;
            if (!suppressToast) {
                this.toast.showError(typeof detail === "string" ? detail : JSON.stringify(detail));
            }
            throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
        }

        return payload;
    }

    getStatus(options = {}) {
        return this.request("/api/status", options);
    }

    getConfig() {
        return this.request("/api/config");
    }

    saveConfig(configPayload) {
        return this.request("/api/config", { method: "POST", body: configPayload });
    }

    setArmed(arm) {
        return this.request("/api/arm", { method: "POST", body: { arm } });
    }

    snapCamera(targetId) {
        return this.request(`/api/snap/${encodeURIComponent(targetId)}`, { method: "POST" });
    }

    verify2FA(code) {
        return this.request("/api/verify_2fa", { method: "POST", body: { code } });
    }
}
