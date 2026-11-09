(() => {
  const password = document.getElementById("login-password");
  const toggle = document.getElementById("password-toggle");
  if (password && toggle) {
    const username = document.getElementById("login-user");
    const fields = [username, password];

    // Fragment links also work without script or popover support, preserving typed credentials.
    if ("popoverTargetElement" in HTMLButtonElement.prototype) {
      function popoverButton(link, panel, action) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = link.className;
        if (link.id) button.id = link.id;
        button.textContent = link.textContent;
        button.popoverTargetElement = panel;
        button.popoverTargetAction = action;
        link.replaceWith(button);
      }

      for (const panel of document.querySelectorAll(".login-help")) {
        const opener = document.querySelector(`a[href="#${panel.id}"]`);
        const closer = panel.querySelector('a[href^="#"]');
        panel.popover = "auto";
        popoverButton(opener, panel, "toggle");
        popoverButton(closer, panel, "hide");
        if (location.hash === "#" + panel.id) panel.showPopover();
      }
    }

    function setError(input, message) {
      const error = document.getElementById(input.id + "-error");
      error.textContent = message;
      if (message) input.setAttribute("aria-invalid", "true");
      else input.removeAttribute("aria-invalid");
    }

    for (const input of fields) {
      input.addEventListener("input", () => setError(input, ""));
    }
    password.form.addEventListener("submit", event => {
      setError(username, username.value.trim() ? "" : "请输入用户名。");
      setError(password, password.value ? "" : "请输入密码。");
      const invalid = fields.find(input => input.hasAttribute("aria-invalid"));
      if (invalid) {
        event.preventDefault();
        invalid.focus();
        return;
      }
      // Hand a password field to the browser's credential manager even after showing it.
      password.type = "password";
      toggle.title = "显示密码";
      toggle.setAttribute("aria-label", "显示密码");
    });

    toggle.hidden = false;
    toggle.addEventListener("click", () => {
      const revealing = password.type === "password";
      password.type = revealing ? "text" : "password";
      toggle.title = revealing ? "隐藏密码" : "显示密码";
      toggle.setAttribute("aria-label", toggle.title);
    });
  }

  const reveal = document.getElementById("account-reveal");
  if (reveal) {
    const inputs = document.querySelectorAll('#password-form input[type="password"]');
    reveal.hidden = false;
    reveal.addEventListener("change", event => {
      for (const input of inputs) input.type = event.target.checked ? "text" : "password";
    });
  }

  const equipmentForm = document.querySelector(".equipment-file form[novalidate]");
  if (equipmentForm) equipmentForm.addEventListener("input", event => {
    const input = event.target;
    if (input.getAttribute("aria-invalid") !== "true") return;
    const message = document.getElementById(input.id + "-error");
    if (!message) return;
    message.hidden = true;
    input.removeAttribute("aria-invalid");
    const descriptions = input.getAttribute("aria-describedby").split(" ").filter(id => id !== message.id);
    if (descriptions.length) input.setAttribute("aria-describedby", descriptions.join(" "));
    else input.removeAttribute("aria-describedby");
  });

  const fill = document.getElementById("fill-examples");
  if (fill) {
    const parameters = document.querySelectorAll("#equipment-parameters input[data-example]");
    const status = document.getElementById("example-status");
    fill.hidden = false;
    fill.addEventListener("click", () => {
      let filled = 0;
      for (const input of parameters) {
        if (input.value !== "") continue;
        input.value = input.dataset.example;
        input.dispatchEvent(new Event("input", {bubbles: true}));
        filled += 1;
      }
      status.textContent = filled ? `已用示例补全 ${filled} 项，请核对后保存。` : "没有可补全的空项。";
    });
  }
})();
