// A side sheet: opens over the page, takes focus, closes on Escape and gives focus back.
// Sheets stack, so closing a proof returns to the arena it was opened from.

const stack = [];

export function sheet(root) {
  let returnTo = null;
  const close = () => {
    if (root.hidden) return;
    root.hidden = true;
    stack.splice(stack.indexOf(api), 1);
    if (returnTo?.isConnected) returnTo.focus();
  };
  const open = () => {
    if (!root.hidden) return;
    returnTo = document.activeElement;
    root.hidden = false;
    stack.push(api);
    root.querySelector("[data-close]").focus();
  };
  const api = { open, close, get isOpen() { return !root.hidden; } };
  root.querySelector("[data-close]").addEventListener("click", close);
  return api;
}

export function closeTop() {
  const top = stack.at(-1);
  top?.close();
  return Boolean(top);
}
