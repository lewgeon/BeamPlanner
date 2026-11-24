(() => {
  "use strict";

  const tip = document.createElement("div");
  const label = document.createElement("span");
  const detail = document.createElement("span");
  tip.className = "workbench-tip";
  tip.hidden = true;
  tip.setAttribute("aria-hidden", "true");
  detail.className = "workbench-tip-detail";
  tip.append(label, detail);
  document.body.append(tip);

  function show(text, interval, x, y) {
    label.textContent = text;
    detail.textContent = interval;
    detail.hidden = !interval;
    tip.hidden = false;
    const {offsetWidth: width, offsetHeight: height} = tip;
    const maxLeft = innerWidth - width - 8;
    const left = interval ? x - width / 2 : x + 10 <= maxLeft ? x + 10 : x - width - 10;
    const top = interval ? (y < height + 14 ? y + 16 : y - height - 10) : y - height - 6;
    tip.style.left = Math.max(8, Math.min(left, maxLeft)) + "px";
    tip.style.top = Math.max(8, Math.min(top, innerHeight - height - 8)) + "px";
  }

  function hide() {
    tip.hidden = true;
  }

  window.addEventListener("scroll", hide, {capture: true, passive: true});
  window.addEventListener("resize", hide);
  window.addEventListener("blur", hide);
  window.BeamTimeTooltip = {show, hide};
})();
