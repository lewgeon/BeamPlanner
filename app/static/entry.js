(() => {
  const password = document.getElementById("login-password");
  const toggle = document.getElementById("password-toggle");
  if (password && toggle) {
    const username = document.getElementById("login-user");
    const fields = [username, password];

    function setError(input, message) {
      const error = document.getElementById(input.id + "-error");
      error.textContent = message;
      error.hidden = !message;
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
      toggle.textContent = "显示";
      toggle.setAttribute("aria-label", "显示密码");
    });

    toggle.hidden = false;
    toggle.addEventListener("click", () => {
      const revealing = password.type === "password";
      password.type = revealing ? "text" : "password";
      toggle.textContent = revealing ? "隐藏" : "显示";
      toggle.setAttribute("aria-label", revealing ? "隐藏密码" : "显示密码");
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

  const fill = document.getElementById("fill-examples");
  if (fill) {
    const parameters = document.querySelectorAll("#equipment-parameters input[data-example]");
    const status = document.getElementById("example-status");
    fill.hidden = false;
    fill.addEventListener("click", () => {
      let filled = 0;
      for (const input of parameters) {
        // An unfinished number such as "-" can have an empty value while the user is typing.
        if (input.value !== "" || input.validity.badInput) continue;
        input.value = input.dataset.example;
        filled += 1;
      }
      status.textContent = filled ? `已用示例补全 ${filled} 项，请核对后保存。` : "没有可补全的空项。";
    });
  }
})();
