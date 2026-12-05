export class ToastManager {
    constructor(containerEl) {
        this.container = containerEl;
    }

    /**
     * Renders a toast message. Error toasts never auto-dismiss and require clicking the close X.
     */
    show(message, { title = "Error", variant = "danger", persistent = true } = {}) {
        const toastEl = document.createElement("div");
        toastEl.className = `toast border-0 shadow text-bg-${variant}`;
        toastEl.setAttribute("role", "alert");
        toastEl.setAttribute("aria-live", "assertive");
        toastEl.setAttribute("aria-atomic", "true");

        const header = document.createElement("div");
        header.className = `toast-header text-bg-${variant} border-0`;

        const strong = document.createElement("strong");
        strong.className = "me-auto small";
        strong.textContent = title;

        const closeBtn = document.createElement("button");
        closeBtn.type = "button";
        closeBtn.className = "btn-close btn-close-white ms-2";
        closeBtn.setAttribute("data-bs-dismiss", "toast");
        closeBtn.setAttribute("aria-label", "Close");

        header.appendChild(strong);
        header.appendChild(closeBtn);

        const body = document.createElement("div");
        body.className = "toast-body small pt-0";
        body.textContent = message;

        toastEl.appendChild(header);
        toastEl.appendChild(body);
        this.container.appendChild(toastEl);

        if (window.bootstrap && window.bootstrap.Toast) {
            const instance = new window.bootstrap.Toast(toastEl, {
                autohide: !persistent,
                delay: 3500,
            });
            toastEl.addEventListener("hidden.bs.toast", () => toastEl.remove());
            instance.show();
        } else {
            toastEl.classList.add("show");
            closeBtn.addEventListener("click", () => toastEl.remove());
        }
    }

    showError(message, title = "Blink Bridge Error") {
        this.show(message, { title, variant: "danger", persistent: true });
    }

    showSuccess(message, title = "Success") {
        this.show(message, { title, variant: "success", persistent: false });
    }
}
