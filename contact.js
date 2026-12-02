(() => {
  const form = document.getElementById("contact-form");
  if (!form) return;

  const submitBtn = form.querySelector(".connect-submit");
  const labelEl = form.querySelector(".connect-submit-label");
  const arrowEl = form.querySelector(".connect-submit-arrow");
  const statusEl = document.getElementById("contact-status");

  const nameInput = form.elements.namedItem("name");
  const emailInput = form.elements.namedItem("email");
  const subjectInput = form.elements.namedItem("subject");
  const messageInput = form.elements.namedItem("message");

  const EMAIL_PATTERN = /^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/;
  const endpoint = form.dataset.endpoint || "/api/contact";
  let isSubmitting = false;

  function showStatus(type, title, detail) {
    if (!statusEl) return;
    statusEl.className = `connect-status is-${type}`;
    statusEl.replaceChildren();

    const heading = document.createElement("strong");
    heading.textContent = title;

    const copy = document.createElement("span");
    copy.textContent = detail;

    statusEl.append(heading, copy);
    statusEl.hidden = false;
  }

  function clearStatus() {
    if (!statusEl) return;
    statusEl.hidden = true;
    statusEl.className = "connect-status";
    statusEl.replaceChildren();
  }

  function setSendingState(sending) {
    isSubmitting = sending;
    if (submitBtn) {
      submitBtn.disabled = sending;
      if (sending) {
        submitBtn.setAttribute("aria-busy", "true");
      } else {
        submitBtn.removeAttribute("aria-busy");
      }
    }
    if (labelEl) {
      labelEl.textContent = sending ? "SENDING..." : "SEND MESSAGE";
    }
    if (arrowEl) {
      arrowEl.hidden = sending;
    }
  }

  async function postJson(url, bodyObj) {
    const response = await fetch(url, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
      },
      body: JSON.stringify(bodyObj),
    });

    let payload = null;
    try {
      payload = await response.json();
    } catch {
      payload = null;
    }
    return { response, payload };
  }

  async function tryFallbackDelivery(fallbackUrl, data) {
    const { response, payload } = await postJson(fallbackUrl, {
      Name: data.name,
      Email: data.email,
      Message: data.message,
      _replyto: data.email,
      _subject: data.subject || `Portfolio Inquiry from ${data.name}`,
      _template: "table",
    });

    if (response.ok && payload && (payload.success === true || payload.success === "true")) {
      return { state: "sent" };
    }
    if (payload && typeof payload.message === "string" && /activat/i.test(payload.message)) {
      return { state: "activation" };
    }
    return { state: "error" };
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (isSubmitting) return;

    const name = nameInput ? nameInput.value.trim() : "";
    const email = emailInput ? emailInput.value.trim() : "";
    const subject = subjectInput ? subjectInput.value.trim() : "";
    const message = messageInput ? messageInput.value.trim() : "";

    if (!name) {
      showStatus("error", "REQUIRED FIELD", "Please enter your name.");
      if (nameInput) nameInput.focus();
      return;
    }

    if (!email || !EMAIL_PATTERN.test(email)) {
      showStatus("error", "INVALID EMAIL", "Please enter a valid email address.");
      if (emailInput) emailInput.focus();
      return;
    }

    if (!message) {
      showStatus("error", "REQUIRED FIELD", "Please enter your message.");
      if (messageInput) messageInput.focus();
      return;
    }

    clearStatus();
    setSendingState(true);

    const fallbackEndpoint = form.dataset.fallbackEndpoint || "";

    try {
      let primaryShouldFallback = false;

      try {
        const { response, payload } = await postJson(endpoint, {
          name,
          email,
          subject,
          message,
        });

        if (response.ok && payload && payload.ok === true) {
          form.reset();
          showStatus(
            "success",
            "MESSAGE SENT ✓",
            "Thank you for reaching out. I'll get back to you soon."
          );
          return;
        }

        if (response.status === 400 || response.status === 429) {
          showStatus(
            "error",
            "MESSAGE NOT SENT",
            "Something went wrong. Please try again or contact me directly."
          );
          return;
        }

        if (
          response.status === 503 ||
          response.status === 404 ||
          response.status === 405 ||
          response.status === 501
        ) {
          primaryShouldFallback = true;
        }
      } catch {
        primaryShouldFallback = true;
      }

      if (primaryShouldFallback && fallbackEndpoint) {
        try {
          const result = await tryFallbackDelivery(fallbackEndpoint, {
            name,
            email,
            subject,
            message,
          });
          if (result.state === "sent") {
            form.reset();
            showStatus(
              "success",
              "MESSAGE SENT ✓",
              "Thank you for reaching out. I'll get back to you soon."
            );
            return;
          }
          if (result.state === "activation") {
            showStatus(
              "error",
              "ONE-TIME ACTIVATION NEEDED",
              "Check adrindalmeda14@gmail.com for the FormSubmit activation link, click Activate Form once, then send again."
            );
            return;
          }
        } catch {
          // Fall through to generic failure banner.
        }
      }

      showStatus(
        "error",
        "MESSAGE NOT SENT",
        "Something went wrong. Please try again or contact me directly."
      );
    } finally {
      setSendingState(false);
    }
  });
})();
