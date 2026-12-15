// Pictures inside the rich letter editor (#richBodyEditor), shared by the new-letter and edit pages.
(function () {
    const css = document.createElement('style');
    css.textContent = `
        .editor-image-bar { display:flex; gap:4px; align-items:center; flex-wrap:wrap; background:#f1f5f9; border:1px solid #dee2e6; border-top:none; padding:4px 6px; border-radius:0 0 6px 6px; }
        #richBodyEditor img { cursor:pointer; height:auto; }
        #richBodyEditor img.img-selected { outline:3px solid #2563eb; outline-offset:2px; }`;
    document.head.appendChild(css);
    function editorChanged() {
        if (typeof syncEditorToHidden === 'function') syncEditorToHidden();
        if (typeof syncLivePreview === 'function') syncLivePreview();
    }
    // --- Pictures inside the editor -------------------------------------------------
    // Pictures live in the body itself as data: URLs, so they are saved with the letter,
    // survive edits, and the server turns them into real Word pictures (width from the editor).
    const EDITOR_IMG_MAX_PX = 1400;   // downscale big photos before embedding
    const EDITOR_IMG_MAX_CHARS = 600000; // per picture: the hosting refuses requests above 4.5 MB
    const EDITOR_IMG_DEFAULT_W = 288; // 3 inches at 96 dpi
    const EDITOR_IMG_MAX_W = 576;     // ~ text width of the letter

    function fileToEmbeddedDataUrl(file) {
        return new Promise((resolve, reject) => {
            const reader = new FileReader();
            reader.onerror = reject;
            reader.onload = () => {
                const img = new Image();
                img.onerror = reject;
                img.onload = () => {
                    const draw = (maxPx, type) => {
                        const scale = Math.min(1, maxPx / Math.max(img.width, img.height));
                        const c = document.createElement('canvas');
                        c.width = Math.max(1, Math.round(img.width * scale)); c.height = Math.max(1, Math.round(img.height * scale));
                        const ctx = c.getContext('2d');
                        if (type === 'image/jpeg') { ctx.fillStyle = '#fff'; ctx.fillRect(0, 0, c.width, c.height); }
                        ctx.drawImage(img, 0, 0, c.width, c.height);
                        return c.toDataURL(type, 0.85);
                    };
                    // PNG keeps logos and stamps sharp and transparent; big photos become JPEG (on white).
                    let url = file.type === 'image/jpeg' ? '' : draw(EDITOR_IMG_MAX_PX, 'image/png');
                    for (let px = EDITOR_IMG_MAX_PX; (!url || url.length > EDITOR_IMG_MAX_CHARS) && px >= 500; px -= 300)
                        url = draw(px, 'image/jpeg');
                    resolve({ url, w: img.width });
                };
                img.src = reader.result;
            };
            reader.readAsDataURL(file);
        });
    }

    async function insertEditorImages(files) {
        const editor = document.getElementById('richBodyEditor');
        if (!editor) return;
        for (const file of files) {
            if (!file || !file.type.startsWith('image/')) continue;
            let data;
            try { data = await fileToEmbeddedDataUrl(file); } catch (e) { alert('تعذر قراءة الصورة'); continue; }
            const w = Math.min(EDITOR_IMG_DEFAULT_W, data.w);
            const p = document.createElement('p');
            p.style.textAlign = 'center';
            p.innerHTML = `<img src="${data.url}" style="width: ${w}px; max-width: 100%;">`;
            editor.focus();
            if (typeof restoreSavedSelection === 'function') restoreSavedSelection();
            const sel = window.getSelection();
            let block = sel && sel.rangeCount && editor.contains(sel.anchorNode) ? sel.anchorNode : null;
            while (block && block.parentNode !== editor) block = block.parentNode;
            if (block) block.after(p); else editor.appendChild(p);
            const after = document.createElement('p'); after.innerHTML = '<br>';
            if (!p.nextSibling) p.after(after);
            const r = document.createRange(); r.setStartAfter(p); r.collapse(true);
            sel.removeAllRanges(); sel.addRange(r); if (typeof saveCurrentSelection === 'function') saveCurrentSelection();
        }
        editorChanged();
    }

    // Pictures pasted together with text (Word, web pages) arrive as blob:/file: URLs that the
    // server cannot read: embed blob ones, drop the rest.
    function embedPastedImages() {
        const editor = document.getElementById('richBodyEditor');
        if (!editor) return;
        editor.querySelectorAll('img').forEach(img => {
            const src = img.getAttribute('src') || '';
            if (src.startsWith('data:image/')) {
                if (!img.style.width) img.style.width = Math.min(EDITOR_IMG_MAX_W, img.naturalWidth || EDITOR_IMG_DEFAULT_W) + 'px';
                img.style.maxWidth = '100%';
                if (src.length > EDITOR_IMG_MAX_CHARS) {
                    fetch(src).then(r => r.blob()).then(fileToEmbeddedDataUrl)
                        .then(d => { img.src = d.url; editorChanged(); }).catch(() => {});
                }
                return;
            }
            if (src.startsWith('blob:')) {
                fetch(src).then(r => r.blob()).then(fileToEmbeddedDataUrl).then(d => {
                    img.src = d.url;
                    img.style.width = Math.min(EDITOR_IMG_DEFAULT_W, d.w) + 'px';
                    img.style.maxWidth = '100%';
                    editorChanged();
                }).catch(() => img.remove());
                return;
            }
            img.remove();
        });
    }

    function initEditorImages() {
        const editor = document.getElementById('richBodyEditor');
        const input = document.getElementById('editorImageInput');
        const bar = document.getElementById('editorImageBar');
        if (!editor || !input || !bar) return;
        let selectedImg = null;
        input.addEventListener('change', () => { insertEditorImages(Array.from(input.files)); input.value = ''; });
        const hideBar = () => { if (selectedImg) selectedImg.classList.remove('img-selected'); selectedImg = null; bar.style.display = 'none'; };
        editor.addEventListener('click', (e) => {
            if (e.target.tagName === 'IMG') {
                if (selectedImg) selectedImg.classList.remove('img-selected');
                selectedImg = e.target; selectedImg.classList.add('img-selected');
                bar.style.display = 'flex';
            } else hideBar();
        });
        bar.addEventListener('mousedown', e => e.preventDefault());
        bar.addEventListener('click', (e) => {
            const btn = e.target.closest('button');
            if (!btn || !selectedImg) return;
            if (btn.dataset.act === 'delete') { selectedImg.remove(); hideBar(); }
            else { selectedImg.style.width = btn.dataset.w + 'px'; selectedImg.style.height = ''; }
            editorChanged();
        });
        editor.addEventListener('drop', (e) => {
            const files = Array.from(e.dataTransfer?.files || []).filter(f => f.type.startsWith('image/'));
            if (!files.length) return;
            e.preventDefault(); insertEditorImages(files);
        });
    }
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', initEditorImages);
    else initEditorImages();


    window.insertEditorImages = insertEditorImages;
    window.embedPastedImages = embedPastedImages;

    // Paste: a copied picture/screenshot is embedded; pictures inside pasted HTML are fixed up.
    document.addEventListener('DOMContentLoaded', () => {
        const editor = document.getElementById('richBodyEditor');
        if (!editor || editor.dataset.imgPaste) return;
        editor.dataset.imgPaste = '1';
        editor.addEventListener('paste', (e) => {
            const items = Array.from(e.clipboardData?.items || []);
            const imgs = items.filter(i => i.kind === 'file' && i.type.startsWith('image/')).map(i => i.getAsFile());
            const hasHtml = items.some(i => i.type === 'text/html');
            if (imgs.length && !hasHtml) {
                e.preventDefault();
                e.stopImmediatePropagation();
                if (typeof saveCurrentSelection === 'function') saveCurrentSelection();
                insertEditorImages(imgs);
                return;
            }
            setTimeout(() => { embedPastedImages(); editorChanged(); }, 20);
        }, true);
    });
})();
