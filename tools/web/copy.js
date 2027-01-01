for (const button of document.querySelectorAll("pre + button")) {
  button.addEventListener("click", async () => {
    const code = button.previousElementSibling;
    try {
      if (navigator.clipboard) {
        await navigator.clipboard.writeText(code.textContent);
      } else {
        // HTTP on a private network may lack the secure-context Clipboard API.
        const selection = window.getSelection();
        selection.selectAllChildren(code);
        if (!document.execCommand("copy")) throw new Error();
        selection.removeAllRanges();
      }
      button.textContent = "コピーしました";
    } catch {
      button.textContent = "コピーできませんでした";
    }
    setTimeout(() => { button.textContent = "コピー"; }, 1800);
  });
}
