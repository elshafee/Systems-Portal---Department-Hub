/* Sign-in pages: six boxes for the code, sent by itself when complete, and a copy button for the set-up key. */
(() => {
  const field = document.getElementById('code');
  if (field) {
    const holder = field.closest('.code');
    const boxes = [...holder.querySelectorAll('.boxes i')];
    const western = (text) =>
      text.replace(/[٠-٩]/g, (d) => d.charCodeAt(0) - 0x660).replace(/[۰-۹]/g, (d) => d.charCodeAt(0) - 0x6f0);
    let sent = false;
    const draw = () => {
      field.value = western(field.value).replace(/\D/g, '').slice(0, 6);
      boxes.forEach((box, i) => {
        box.textContent = field.value[i] || '';
        box.classList.toggle('has', i < field.value.length);
        box.classList.toggle('next', i === Math.min(field.value.length, 5));
      });
      // The caret is hidden, so typing always continues at the end
      field.setSelectionRange(field.value.length, field.value.length);
      if (field.value.length === 6 && !sent) {
        sent = true;
        field.form.requestSubmit();
      }
    };
    field.removeAttribute('maxlength'); // "123 456" may be pasted with its space
    holder.classList.add('boxed');
    field.addEventListener('input', draw);
    field.addEventListener('click', draw);
    draw();
  }

  document.querySelectorAll('form').forEach((form) =>
    form.addEventListener('submit', () => {
      form.querySelector('.main-button')?.classList.add('is-busy');
    }),
  );
  addEventListener('pageshow', (e) => {
    if (e.persisted) location.reload(); // coming back with the browser's Back button
  });

  const copy = document.querySelector('.copy');
  copy?.addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(document.querySelector('.key').textContent.trim());
      copy.textContent = 'تم النسخ';
    } catch {
      copy.textContent = 'انسخ المفتاح يدوياً';
    }
  });
})();
