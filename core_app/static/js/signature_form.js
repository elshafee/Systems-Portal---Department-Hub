/* The signatures part of a letter's form (templates/_signers.html). Needs signatures.js.
   Everything is kept in two hidden fields, `signers` and `main_signature`, which the server reads. */
function SignatureForm(firstSigners, firstMain) {
  const MAX = 5;
  const $ = (id) => document.getElementById(id);
  let signers = [];
  let main = {};

  const filled = () => signers.filter((s) => s.title || s.name);

  function sync(tell = false) {
    $('signers_hidden').value = JSON.stringify(filled());
    $('main_signature_hidden').value = JSON.stringify(main);
    $('addSigner').disabled = signers.length >= MAX;
    $('resetPlaces').hidden = !main.place && !main.qr && !signers.some((s) => s.place);
    $('qrTools').hidden = !$('add_qr').checked;
    $('qrBack').hidden = !main.qr_box && !main.qr_size;
    $('qrPageBox').hidden = !main.qr_box;
    $('qrPage').value = main.qr_box?.[0] || 'first';
    const side = main.qr_box?.[3] || main.qr_size || 59.5;
    $('qrSize').value = side;
    $('qrSizeText').textContent = `${(side / 28.35).toFixed(1)} سم`;
    if (tell) $('signers_hidden').dispatchEvent(new Event('change', { bubbles: true }));
  }

  // Its words changed, so the width measured on the page no longer holds
  function remeasure(signature) {
    if (signature.place) signature.place[2] = 0;
  }

  function card(signer, number) {
    const box = document.createElement('div');
    box.className = 'sg-card';
    const head = document.createElement('div');
    head.className = 'sg-card-head';
    head.append(`موقّع إضافي ${number}`);
    const remove = document.createElement('button');
    remove.type = 'button';
    remove.className = 'btn btn-sm btn-outline-danger bi bi-x-lg';
    remove.setAttribute('aria-label', 'حذف التوقيع');
    remove.addEventListener('click', () => {
      signers.splice(signers.indexOf(signer), 1);
      draw();
      sync(true);
    });
    head.append(remove);
    const name = document.createElement('input');
    name.className = 'form-control form-control-sm sg-name';
    name.placeholder = 'الاسم';
    name.maxLength = 200;
    name.setAttribute('aria-label', 'اسم الموقّع');
    name.value = signer.name || '';
    name.addEventListener('input', () => {
      signer.name = name.value.trim();
      remeasure(signer);
      sync();
    });
    const titles = Signatures.titles(signer.title, (text) => {
      signer.title = text;
      remeasure(signer);
      sync(true);
    });
    box.append(head, titles, name);
    return box;
  }

  function draw() {
    $('signerRows').replaceChildren(...signers.map((s, i) => card(s, i + 1)));
  }

  function set(list, first = main) {
    signers = list.map((s) => ({ ...s }));
    main = { ...first };
    $('mainTitles').replaceChildren(
      Signatures.titles(
        main.titles,
        (text) => {
          main.titles = text;
          remeasure(main);
          sync(true);
        },
        { least: 0, add: 'إضافة منصب للموقّع الأول' },
      ),
    );
    draw();
    sync();
  }

  $('addSigner').addEventListener('click', () => {
    signers.push({ title: '', name: '' });
    draw();
    sync();
    $('signerRows').lastElementChild.querySelector('input').focus();
  });
  $('resetPlaces').addEventListener('click', () => {
    signers.forEach((s) => delete s.place);
    delete main.place;
    delete main.qr;
    sync(true);
  });
  $('add_qr').addEventListener('change', () => sync());
  $('qrSize').addEventListener('input', () => {
    const side = Number($('qrSize').value);
    if (main.qr_box) main.qr_box[3] = side;
    else main.qr_size = side;
    sync();
  });
  $('qrSize').addEventListener('change', () => sync(true));
  $('qrPage').addEventListener('change', () => {
    main.qr_box[0] = $('qrPage').value;
    sync(true);
  });
  $('qrBack').addEventListener('click', () => {
    delete main.qr_box;
    delete main.qr_size;
    delete main.qr;
    sync(true);
  });
  set(firstSigners, firstMain);

  return {
    set,
    /** Called by Signatures.drag with {name: [x, y, width]} of every signature, or {qr_box: [page, left, top, side]}. */
    savePlaces(places) {
      if (places.main) main.place = places.main;
      if (places.qr) main.qr = places.qr;
      if (places.qr_box) {
        main.qr_box = places.qr_box;
        delete main.qr;
      }
      filled().forEach((s, i) => {
        if (places[i]) s.place = places[i];
      });
      sync(true);
    },
  };
}
