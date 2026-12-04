/* DocAgent — interface (JavaScript sans dépendance) */
(function () {
  'use strict';

  var app = document.getElementById('app');
  var S = { config: null, doc: null, filter: 'en_attente', sel: null, chatBlock: null, poll: null, compare: false, ctrl: {}, editOpen: {} };

  /* ------------------------------------------------------------ utilitaires */
  function esc(v) {
    return String(v == null ? '' : v).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function $(s, el) { return (el || document).querySelector(s); }
  function $$(s, el) { return Array.prototype.slice.call((el || document).querySelectorAll(s)); }
  function api(path, opts) {
    opts = opts || {};
    if (opts.json) { opts.body = JSON.stringify(opts.json); opts.headers = { 'Content-Type': 'application/json' }; delete opts.json; }
    return fetch(path, opts).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (d) {
        if (!r.ok) throw new Error(typeof d.detail === 'string' ? d.detail : (d.detail ? JSON.stringify(d.detail) : 'Erreur ' + r.status));
        return d;
      });
    });
  }
  var toastT;
  function toast(msg, err) {
    var t = document.getElementById('toast');
    t.textContent = msg; t.className = 'show' + (err ? ' err' : '');
    clearTimeout(toastT); toastT = setTimeout(function () { t.className = ''; }, 3200);
  }
  function fmtDate(iso) {
    if (!iso) return '';
    try { return new Date(iso).toLocaleString('fr-FR', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit' }); } catch (e) { return iso; }
  }
  function money(n) { return n == null ? '—' : Math.round(n).toLocaleString('fr-FR').replace(/ | /g, ' ') + ' €'; }
  function sevTag(s) { return '<span class="tag ' + ({ critique: 'bad', attention: 'warn', info: 'info' }[s] || '') + '">' + esc(s) + '</span>'; }
  function verdictTag(v) { return '<span class="tag ' + ({ 'sûr': 'ok', 'à vérifier': 'warn', 'risqué': 'bad' }[v] || '') + '">Critic : ' + esc(v || '—') + '</span>'; }
  var STATUT = { en_attente: 'en attente', 'acceptée': 'acceptée', 'refusée': 'refusée', 'à_vérifier': 'à vérifier' };

  /* diff mot à mot (LCS) */
  function diff(a, b) {
    a = a || ''; b = b || '';
    var A = a.split(/(\s+)/), B = b.split(/(\s+)/);
    if (A.length * B.length > 160000) return { a: '<del>' + esc(a) + '</del>', b: '<ins>' + esc(b) + '</ins>' };
    var n = A.length, m = B.length, dp = [];
    for (var i = 0; i <= n; i++) { dp.push(new Uint16Array(m + 1)); }
    for (i = n - 1; i >= 0; i--) for (var j = m - 1; j >= 0; j--)
      dp[i][j] = A[i] === B[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
    var oa = '', ob = ''; i = 0; j = 0;
    while (i < n && j < m) {
      if (A[i] === B[j]) { oa += esc(A[i]); ob += esc(B[j]); i++; j++; }
      else if (dp[i + 1][j] >= dp[i][j + 1]) { oa += '<del>' + esc(A[i]) + '</del>'; i++; }
      else { ob += '<ins>' + esc(B[j]) + '</ins>'; j++; }
    }
    while (i < n) oa += '<del>' + esc(A[i++]) + '</del>';
    while (j < m) ob += '<ins>' + esc(B[j++]) + '</ins>';
    return { a: oa.replace(/<\/del><del>/g, ''), b: ob.replace(/<\/ins><ins>/g, '') };
  }

  function mdTable(text) {
    var rows = text.split('\n').filter(function (l) { return /^\|/.test(l.trim()) && !/^\|[\s:|-]+\|?$/.test(l.trim()); });
    return '<table class="md-table">' + rows.map(function (l, i) {
      var cells = l.trim().replace(/^\||\|$/g, '').split('|');
      return '<tr>' + cells.map(function (c) { return i === 0 ? '<th>' + esc(c.trim()) + '</th>' : '<td>' + esc(c.trim()) + '</td>'; }).join('') + '</tr>';
    }).join('') + '</table>';
  }

  function blockHtml(b, inner, cls) {
    cls = 'blk ' + (cls || '');
    var attrs = ' data-block="' + esc(b.id) + '" class="' + cls + '"';
    if (b.type === 'heading') { var l = Math.min(Math.max(b.level || 1, 1), 3); return '<h' + l + attrs + '>' + inner + '</h' + l + '>'; }
    if (b.type === 'table') return '<div' + attrs + '>' + mdTable(b.text) + '</div>';
    if (b.type === 'list') return '<ul' + attrs + '>' + b.text.split('\n').map(function (li) { return '<li>' + esc(li.replace(/^([-*•]|\d+\))\s+/, '')) + '</li>'; }).join('') + '</ul>';
    return '<p' + attrs + '>' + inner + '</p>';
  }

  /* ------------------------------------------------------------ routeur */
  function route() {
    clearTimeout(S.poll);
    var h = location.hash.replace(/^#/, '') || '/';
    var p = h.split('/').filter(Boolean);
    $$('.mainnav a').forEach(function (a) { a.classList.toggle('actif', a.dataset.nav === p[0] || (p[0] === 'doc' && a.dataset.nav === 'documents')); });
    window.scrollTo(0, 0);
    if (!p.length) return landing();
    if (p[0] === 'documents') return dashboard();
    if (p[0] === 'import') return importPage();
    if (p[0] === 'doc' && p[1]) return docPage(p[1], p[2] || 'analyse');
    app.innerHTML = '<div class="vide">Page introuvable. <a href="#/">Accueil</a></div>';
  }
  window.addEventListener('hashchange', route);

  /* ------------------------------------------------------------ landing */
  var AGENT_INFO = [
    ['Document Parser', 'Extrait PDF, DOCX, TXT et structure titres, paragraphes et tableaux.'],
    ['Analyst', 'Objectifs, thèmes, orthographe, clarté, structure.'],
    ['Consistency', 'Contradictions, données manquantes ou incohérentes, avec les passages en preuve.'],
    ['RAG', 'Vérifie les faits dans votre base documentaire et cite ses sources.'],
    ['Editor', 'Propose des corrections localisées qui respectent le sens.'],
    ['Critic', 'Contrôle chaque proposition : sens, omissions, faits non justifiés.'],
    ['Finalization', 'Assemble ce que vous avez approuvé et prépare l\'export.']
  ];
  function landing() {
    app.innerHTML =
      '<section class="hero fade-in"><div>' +
        '<div class="eyebrow">Analyse documentaire multi-agents</div>' +
        '<h1>Des documents corrigés, vérifiés, et validés par vous.</h1>' +
        '<p>DocAgent fait relire votre document par sept agents spécialisés. Chaque problème est prouvé par un passage ou une source, chaque correction est contrôlée, et rien n\'est modifié sans votre accord.</p>' +
        '<div class="row" style="margin-top:1.4rem">' +
          '<button class="btn" id="try-demo" type="button">Essayer avec le document d\'exemple</button>' +
          '<a class="btn sec" href="#/import">Importer un document</a>' +
        '</div></div>' +
        '<div class="pipeline-mini" aria-label="Les sept agents">' +
          AGENT_INFO.map(function (a, i) { return '<div><b>' + (i + 1) + '</b><span><strong>' + a[0] + '</strong> · ' + a[1] + '</span></div>'; }).join('') +
        '</div></section>' +
      '<section class="grid3 features">' +
        feature('✓', 'Preuves, pas d\'affirmations', 'Chaque incohérence cite les passages concernés. Une hypothèse est toujours signalée comme telle.') +
        feature('⇄', 'Avant / après, phrase par phrase', 'Ajouts, suppressions et reformulations sont surlignés. Acceptez, refusez ou laissez à vérifier, avec un motif.') +
        feature('⟲', 'Historique complet', 'Version originale conservée, chaque décision journalisée, restauration en un clic, export PDF, DOCX ou Markdown.') +
      '</section>';
    $('#try-demo').addEventListener('click', loadDemo);
  }
  function feature(ic, t, d) { return '<div class="card"><div class="icon">' + ic + '</div><h3>' + t + '</h3><p>' + d + '</p></div>'; }
  function loadDemo(ev) {
    if (ev && ev.target) ev.target.disabled = true;
    api('/api/documents/demo', { method: 'POST' }).then(function (d) {
      return api('/api/documents/' + d.id + '/analyze', { method: 'POST' }).then(function () { location.hash = '#/doc/' + d.id + '/analyse'; });
    }).catch(function (e) { toast(e.message, true); if (ev && ev.target) ev.target.disabled = false; });
  }

  /* ------------------------------------------------------------ dashboard */
  function dashboard() {
    app.innerHTML = '<div class="vide">Chargement…</div>';
    api('/api/documents').then(function (docs) {
      app.innerHTML = '<div class="page-head fade-in"><div><h1>Vos documents</h1><div class="muted">' + docs.length + ' document(s)</div></div>' +
        '<div class="row"><button class="btn sec" id="demo2" type="button">Document d\'exemple</button><a class="btn" href="#/import">＋ Nouveau document</a></div></div>' +
        (docs.length ? '<div class="doc-list">' + docs.map(function (d) {
          var st = d.analysis ? (d.analysis === 'en_cours' ? '<span class="tag info">analyse en cours</span>' : '<span class="tag ok">analysé</span>') : '<span class="tag">non analysé</span>';
          return '<article class="card doc-card fade-in"><div class="row" style="justify-content:space-between">' + st +
            '<span class="meta">v' + d.current_version + '</span></div>' +
            '<h3>' + esc(d.title) + '</h3>' +
            '<div class="meta">' + esc(d.source) + ' · modifié le ' + fmtDate(d.updated_at) + '</div>' +
            '<div class="row small" style="margin:.6rem 0"><span class="tag warn">' + d.pending + ' en attente</span><span class="tag ok">' + d.accepted + ' acceptée(s)</span>' +
            (d.warnings && d.warnings.length ? '<span class="tag bad">instruction détectée</span>' : '') + '</div>' +
            '<div class="row"><a class="btn sm" href="#/doc/' + d.id + '/' + (d.analysis ? 'editeur' : 'analyse') + '">Ouvrir</a>' +
            '<a class="btn sm sec" href="#/doc/' + d.id + '/export">Exporter</a>' +
            '<button class="btn sm ghost" data-del="' + d.id + '" type="button">Supprimer</button></div></article>';
        }).join('') + '</div>' : '<div class="card vide">Aucun document pour l\'instant.<br><br><a class="btn" href="#/import">Importer un document</a></div>');
      $('#demo2').addEventListener('click', loadDemo);
      $$('[data-del]').forEach(function (b) {
        b.addEventListener('click', function () {
          if (b.dataset.confirm !== '1') { b.dataset.confirm = '1'; b.textContent = 'Confirmer la suppression'; return; }
          api('/api/documents/' + b.dataset.del, { method: 'DELETE' }).then(function () { toast('Document supprimé'); dashboard(); });
        });
      });
    }).catch(function (e) { app.innerHTML = '<div class="vide">' + esc(e.message) + '</div>'; });
  }

  /* ------------------------------------------------------------ import */
  function importPage() {
    var c = S.config || { max_upload_mb: 10 };
    app.innerHTML = '<div class="page-head fade-in"><div><h1>Importer un document</h1><div class="muted">PDF, DOCX, TXT ou Markdown, jusqu\'à ' + c.max_upload_mb + ' Mo. Les instructions éventuellement présentes dans le document ne sont jamais exécutées.</div></div></div>' +
      '<div class="grid2 fade-in">' +
        '<section class="card"><h2 style="margin-top:0;font-size:1.1rem">Fichier</h2>' +
          '<label class="drop" id="drop" for="file"><input type="file" id="file" accept=".pdf,.docx,.txt,.md">' +
          '<div style="font-size:2rem">⇪</div><strong>Glissez un fichier ici</strong><div class="muted small">ou cliquez pour choisir</div></label>' +
          '<div id="up-status" class="small muted" style="margin-top:.6rem"></div>' +
          '<hr style="border:0;border-top:1px solid var(--bord);margin:1.2rem 0">' +
          '<h2 style="font-size:1.1rem">Pas de document sous la main ?</h2>' +
          '<p class="muted small">Le document d\'exemple contient volontairement des fautes, une contradiction, une date manquante, une phrase ambiguë, une mauvaise organisation et une information vérifiable dans la base documentaire.</p>' +
          '<button class="btn sec" id="demo3" type="button">Charger le document d\'exemple</button></section>' +
        '<section class="card"><h2 style="margin-top:0;font-size:1.1rem">Coller du texte</h2>' +
          '<label for="ptitle">Titre</label><input type="text" id="ptitle" placeholder="Ex. : Compte rendu de réunion">' +
          '<label for="ptext">Texte</label><textarea id="ptext" rows="12" placeholder="Collez votre texte. Les titres peuvent commencer par # ou par un numéro (1. Contexte)."></textarea>' +
          '<div class="row" style="margin-top:.7rem"><button class="btn" id="paste-go" type="button">Analyser ce texte</button></div></section>' +
      '</div>' +
      '<section class="card fade-in" style="margin-top:1rem"><div class="row" style="justify-content:space-between"><h2 style="margin:0;font-size:1.1rem">Base documentaire (RAG)</h2>' +
        '<label class="btn sm sec" for="kbfile" style="margin:0">＋ Ajouter une source<input type="file" id="kbfile" accept=".pdf,.docx,.txt,.md" hidden></label></div>' +
        '<p class="muted small">Le RAG Agent vérifie les faits du document dans ces sources et les cite. Il n\'invente jamais de référence : sans source pertinente, l\'information est marquée « non vérifiable ».</p><div id="kb"></div></section>';
    var drop = $('#drop'), file = $('#file');
    ['dragenter', 'dragover'].forEach(function (e) { drop.addEventListener(e, function (ev) { ev.preventDefault(); drop.classList.add('over'); }); });
    ['dragleave', 'drop'].forEach(function (e) { drop.addEventListener(e, function (ev) { ev.preventDefault(); drop.classList.remove('over'); }); });
    drop.addEventListener('drop', function (ev) { if (ev.dataTransfer.files[0]) upload(ev.dataTransfer.files[0]); });
    file.addEventListener('change', function () { if (file.files[0]) upload(file.files[0]); });
    $('#demo3').addEventListener('click', loadDemo);
    $('#paste-go').addEventListener('click', function () {
      var text = $('#ptext').value.trim();
      if (!text) { toast('Collez d\'abord un texte.', true); return; }
      api('/api/documents/text', { method: 'POST', json: { title: $('#ptitle').value || 'Texte collé', text: text } }).then(startAndGo).catch(function (e) { toast(e.message, true); });
    });
    $('#kbfile').addEventListener('change', function (ev) {
      var f = ev.target.files[0]; if (!f) return;
      var fd = new FormData(); fd.append('file', f);
      api('/api/kb', { method: 'POST', body: fd }).then(function (k) { renderKb(k); toast('Source ajoutée et indexée'); }).catch(function (e) { toast(e.message, true); });
    });
    api('/api/kb').then(renderKb);
  }
  function renderKb(k) {
    $('#kb').innerHTML = '<div class="small muted">Embeddings : ' + esc(k.embeddings) + ' · ' + k.sources.length + ' source(s)</div>' +
      k.sources.map(function (s) { return '<div class="source"><b>' + esc(s.title) + '</b><br><code>' + esc(s.source) + '</code> · ' + s.chunks + ' passages indexés</div>'; }).join('');
  }
  function upload(f) {
    var st = $('#up-status');
    if (f.size > (S.config ? S.config.max_upload_mb : 10) * 1048576) { st.textContent = 'Fichier trop volumineux.'; return; }
    st.textContent = 'Envoi et extraction de « ' + f.name + ' »…';
    var fd = new FormData(); fd.append('file', f);
    api('/api/documents/upload', { method: 'POST', body: fd }).then(startAndGo).catch(function (e) { st.textContent = e.message; toast(e.message, true); });
  }
  function startAndGo(d) {
    return api('/api/documents/' + d.id + '/analyze', { method: 'POST' }).then(function () { location.hash = '#/doc/' + d.id + '/analyse'; });
  }

  /* ------------------------------------------------------------ pages document */
  var TABS = [['analyse', 'Analyse'], ['editeur', 'Éditeur'], ['chat', 'Assistant'], ['historique', 'Historique'], ['export', 'Synthèse & export']];

  function docPage(id, tab, keepScroll) {
    var y = window.scrollY;
    return api('/api/documents/' + id).then(function (d) {
      S.doc = d;
      var pending = d.suggestions.filter(function (s) { return s.status === 'en_attente'; }).length;
      app.innerHTML = '<div class="doc-head fade-in"><div class="muted small"><a href="#/documents">Documents</a> › ' + esc(d.source) + '</div>' +
        '<h1>' + esc(d.title) + '</h1><div class="row small muted">Version ' + d.current_version + ' · modifié le ' + fmtDate(d.updated_at) +
        (d.warnings && d.warnings.length ? ' · <span class="tag bad">' + d.warnings.length + ' instruction(s) adressée(s) à une IA détectée(s), non exécutée(s)</span>' : '') + '</div></div>' +
        '<nav class="tabs" aria-label="Sections du document">' + TABS.map(function (t) {
          return '<a href="#/doc/' + id + '/' + t[0] + '" class="' + (t[0] === tab ? 'actif' : '') + '">' + t[1] +
            (t[0] === 'editeur' && pending ? '<span class="pastille">' + pending + '</span>' : '') + '</a>';
        }).join('') + '</nav><div id="tab"></div>';
      var el = $('#tab');
      ({ analyse: tabAnalyse, editeur: tabEditeur, chat: tabChat, historique: tabHistorique, export: tabExport }[tab] || tabAnalyse)(el, d);
      if (keepScroll) window.scrollTo(0, y);
    }).catch(function (e) { app.innerHTML = '<div class="vide">' + esc(e.message) + '<br><a href="#/documents">Retour aux documents</a></div>'; });
  }
  function reload(keep) { var p = location.hash.split('/'); return docPage(p[2], p[3] || 'analyse', keep !== false); }

  /* ---------- analyse */
  function agentsHtml(run) {
    var ag = run ? run.agents : S.config.agents.map(function (a) { return Object.assign({ status: 'en_attente', trace: [] }, a); });
    var done = ag.filter(function (a) { return /terminé|ignoré|erreur/.test(a.status); }).length;
    return '<div class="progress" aria-label="Progression"><span style="width:' + Math.round(done / ag.length * 100) + '%"></span></div>' +
      '<div class="agents">' + ag.map(function (a, i) {
        var st = { en_attente: '<span class="tag">en attente</span>', en_cours: '<span class="tag violet">en cours…</span>', 'terminé': '<span class="tag ok">terminé</span>',
          erreur: '<span class="tag bad">erreur</span>', 'ignoré': '<span class="tag">non appelé</span>' }[a.status] || a.status;
        return '<div class="agent" data-st="' + esc(a.status) + '"><div class="n">Agent ' + (i + 1) + (a.duration != null ? ' · ' + a.duration + ' s' : '') + '</div><h4>' + esc(a.name) + '</h4>' +
          '<div class="r">' + esc(a.role) + '</div><div class="st">' + st + '</div>' +
          (a.trace && a.trace.length ? '<ul class="trace">' + a.trace.map(function (t) { return '<li>' + esc(t) + '</li>'; }).join('') + '</ul>' : '') + '</div>';
      }).join('') + '</div>';
  }

  function tabAnalyse(el, d) {
    var run = d.run;
    el.innerHTML = '<div class="row" style="justify-content:space-between;margin-bottom:.6rem"><div class="muted small" id="run-info">' +
      (run ? 'Analyse ' + (run.status === 'en_cours' ? 'en cours' : 'du ' + fmtDate(run.finished_at)) + ' · version ' + run.version_number + ' · ' + esc((run.result && run.result.llm) || run.mode) : 'Aucune analyse pour l\'instant.') + '</div>' +
      '<div class="row"><button class="btn sec sm" id="rerun" type="button">Relancer l\'analyse</button>' +
      '<a class="btn sm" href="#/doc/' + d.id + '/editeur">Voir les suggestions →</a></div></div>' +
      '<div id="agents">' + agentsHtml(run) + '</div><div id="results"></div>';
    $('#rerun').addEventListener('click', function () {
      api('/api/documents/' + d.id + '/analyze?force=true', { method: 'POST' }).then(function () { reload(); });
    });
    if (!run) { api('/api/documents/' + d.id + '/analyze', { method: 'POST' }).then(function () { reload(); }); return; }
    if (run.status === 'en_cours') {
      var tick = function () {
        api('/api/runs/' + run.id).then(function (r) {
          if (!$('#agents')) return;
          $('#agents').innerHTML = agentsHtml(r);
          if (r.status === 'en_cours') S.poll = setTimeout(tick, 400); else { toast('Analyse terminée'); reload(); }
        });
      };
      S.poll = setTimeout(tick, 300);
      return;
    }
    renderResults($('#results'), d, run.result || {});
  }

  var CAT_ORDER = ['incohérence', 'contradiction', 'fait contredit par une source', 'information manquante', 'ambiguïté', 'sécurité', 'structure', 'répétition', 'style', 'orthographe', 'clarté', 'fait non vérifiable'];

  function renderResults(el, d, res) {
    var issues = (res.issues || []).slice().sort(function (a, b) { return CAT_ORDER.indexOf(a.category) - CAT_ORDER.indexOf(b.category); });
    var an = res.analysis || {};
    var ctrlSugg = d.suggestions.filter(function (s) { return s.control; })[0];
    el.innerHTML =
      (res.control ? '<section class="card controle fade-in" style="margin-bottom:1rem" id="controle"></section>' : '') +
      '<div class="grid2">' +
        '<section class="card fade-in"><h2 style="margin-top:0;font-size:1.1rem">Problèmes détectés (' + issues.length + ')</h2>' +
          issues.map(issueHtml).join('') + '</section>' +
        '<div>' +
          '<section class="card fade-in"><h2 style="margin-top:0;font-size:1.1rem">Vue d\'ensemble</h2>' +
            '<div class="row small">' + Object.keys(an.stats || {}).map(function (k) { return '<span class="tag">' + an.stats[k] + ' ' + esc(k) + '</span>'; }).join('') + '</div>' +
            '<h3 style="font-size:.95rem">Objectifs identifiés</h3><ul class="small">' + (an.objectifs || []).map(function (o) { return '<li>' + esc(o) + '</li>'; }).join('') + '</ul>' +
            '<h3 style="font-size:.95rem">Thèmes</h3><div class="row">' + (an.themes || []).map(function (t) { return '<span class="tag violet">' + esc(t) + '</span>'; }).join('') + '</div>' +
            '<h3 style="font-size:.95rem">Structure</h3><ol class="small">' + (an.structure || []).map(function (h) { return '<li>' + esc(h.titre) + '</li>'; }).join('') + '</ol></section>' +
          '<section class="card fade-in" style="margin-top:1rem"><h2 style="margin-top:0;font-size:1.1rem">Vérification des faits (RAG)</h2>' +
            ((res.verifications || []).length ? res.verifications.map(function (v) {
              return '<div class="issue" data-sev="' + (v.status === 'contredit' ? 'critique' : v.status === 'confirmé' ? 'info' : 'attention') + '">' +
                '<span class="tag ' + (v.status === 'contredit' ? 'bad' : v.status === 'confirmé' ? 'ok' : 'warn') + '">' + esc(v.status) + '</span>' +
                '<p>« ' + esc(v.claim) + ' »</p><p class="small muted">' + esc(v.explanation) + '</p>' + sourcesHtml(v.sources) + '</div>';
            }).join('') : '<p class="muted small">Aucune affirmation chiffrée à vérifier.</p>') + '</section>' +
        '</div></div>';
    if (res.control) renderControl($('#controle'), res.control, ctrlSugg, d);
  }

  function issueHtml(i) {
    return '<div class="issue" data-sev="' + esc(i.severity) + '"><div class="row">' + sevTag(i.severity) + '<span class="tag violet">' + esc(i.category) + '</span>' +
      '<span class="small muted">' + esc(i.agent) + (i.certain === false ? ' · <b>hypothèse</b>' : '') + ' · confiance ' + Math.round((i.confidence || 0) * 100) + ' %</span></div>' +
      '<p>' + esc(i.message) + '</p>' +
      (i.excerpt && i.category !== 'structure' ? '<div class="preuve"><code>[' + esc(i.block_id) + ']</code> « ' + esc(i.excerpt.length > 220 ? i.excerpt.slice(0, 220) + '…' : i.excerpt) + ' »</div>' : '') +
      (i.evidence || []).filter(function (e) { return e.text !== i.excerpt; }).map(function (e) { return '<div class="preuve">Preuve <code>[' + esc(e.block_id) + ']</code> « ' + esc(e.text) + ' »</div>'; }).join('') +
      sourcesHtml(i.sources) + '</div>';
  }
  function sourcesHtml(src) {
    return (src || []).map(function (s) {
      return '<div class="source"><b>Source : ' + esc(s.title) + '</b>' + (s.section ? ' — ' + esc(s.section) : '') +
        ' <span class="muted">(similarité ' + (s.score != null ? s.score : '—') + ')</span><br>« ' + esc(s.text.length > 260 ? s.text.slice(0, 260) + '…' : s.text) + ' »<br><code>' + esc(s.source) + '</code></div>';
    }).join('');
  }

  /* ---------- contrôle chiffré (défi BGH) */
  function renderControl(el, c, sugg, d) {
    var st = S.ctrl[d.id] || (S.ctrl[d.id] = { off: {}, extra: [] });
    if (!st.init) { st.init = true; c.rows.forEach(function (r, i) { if (r.flags.indexOf('doublon') >= 0) st.off[i] = false; }); }
    var rows = c.rows.map(function (r, i) { return Object.assign({ i: i }, r); }).concat(st.extra.map(function (r, k) { return Object.assign({ i: 'x' + k, sim: true }, r); }));
    function counted(r) { return st.off[r.i] === undefined ? true : st.off[r.i]; }
    function proposedExcluded(r) { return r.flags.length > 0; }
    var initial = rows.reduce(function (s, r) { return s + (typeof r.amount === 'number' ? r.amount : 0); }, 0);
    var corrected = rows.reduce(function (s, r) { return s + (typeof r.amount === 'number' && !proposedExcluded(r) ? r.amount : 0); }, 0);
    var replay = rows.reduce(function (s, r) { return s + (typeof r.amount === 'number' && counted(r) ? r.amount : 0); }, 0);
    el.innerHTML =
      '<div class="row" style="justify-content:space-between"><h2 style="margin:0;font-size:1.1rem">Contrôle chiffré : ' + esc(c.label) + '</h2>' +
      '<span class="tag violet">Peut-on se fier à ce chiffre ?</span></div>' +
      '<p class="regle"><b>Règle de calcul.</b> ' + esc(c.rule) + '</p>' +
      '<div class="compare">' +
        '<div class="case"><span>Total affiché (calculé tel quel)</span><strong>' + money(initial) + '</strong></div><div class="fl">→</div>' +
        '<div class="case corr"><span>Estimé après correction</span><strong>' + money(corrected) + '</strong></div><div class="fl">·</div>' +
        '<div class="case"><span>Écart</span><strong>' + (corrected - initial > 0 ? '+' : '') + money(corrected - initial) + '</strong></div>' +
      '</div>' +
      '<p class="small muted">Texte : budget annoncé ' + money(c.announced && c.announced.amount) + ' · ligne Total du tableau : ' + money(c.stated_total) + '.</p>' +
      '<table><thead><tr><th>Compter</th><th>Poste</th><th class="num">Montant</th><th>Contrôle</th></tr></thead><tbody>' +
      rows.map(function (r) {
        var on = counted(r);
        return '<tr class="' + (r.flags.length ? 'flag' : '') + (on ? '' : ' off') + '"><td><input type="checkbox" data-row="' + r.i + '" ' + (on ? 'checked' : '') + ' aria-label="Compter ' + esc(r.label) + '"></td>' +
          '<td>' + esc(r.label) + (r.sim ? ' <span class="tag info">simulée</span>' : '') + '</td><td class="num">' + (r.amount == null ? '<i>(vide)</i>' : money(r.amount)) + '</td>' +
          '<td>' + (r.flags.length ? r.flags.map(function (f) { return '<span class="tag ' + (f === 'doublon' ? 'violet' : f === 'manquante' ? 'bad' : 'warn') + '">' + esc(f) + '</span>'; }).join(' ') : '<span class="tag ok">RAS</span>') + '</td></tr>';
      }).join('') + '</tbody></table>' +
      '<div class="row small"><b>Rejouer un cas :</b>' +
        '<button class="btn sm sec" data-sim="doublon" type="button">+ ligne en double</button>' +
        '<button class="btn sm sec" data-sim="manquante" type="button">+ montant manquant</button>' +
        '<button class="btn sm sec" data-sim="incoherente" type="button">+ montant négatif</button>' +
        (st.extra.length ? '<button class="btn sm ghost" data-sim="reset" type="button">Réinitialiser</button>' : '') +
        '<span class="muted">Total avec les cases cochées : <b>' + money(replay) + '</b></span></div>' +
      '<h3 style="font-size:.95rem;margin-bottom:.3rem">Décision sur la correction proposée</h3><div id="ctrl-sugg"></div>';
    $$('input[data-row]', el).forEach(function (cb) {
      cb.addEventListener('change', function () { st.off[cb.dataset.row] = cb.checked; renderControl(el, c, sugg, d); });
    });
    $$('[data-sim]', el).forEach(function (b) {
      b.addEventListener('click', function () {
        var k = b.dataset.sim;
        if (k === 'reset') { st.extra = []; st.off = {}; st.init = false; }
        else if (k === 'doublon') { var src = c.rows[0]; st.extra.push({ label: src.label, amount: src.amount, flags: ['doublon'] }); }
        else if (k === 'manquante') st.extra.push({ label: 'Frais de déplacement', amount: null, flags: ['manquante'] });
        else st.extra.push({ label: 'Remboursement partenaire', amount: -500, flags: ['incoherente'] });
        renderControl(el, c, sugg, d);
      });
    });
    var box = $('#ctrl-sugg', el);
    if (sugg) { box.innerHTML = suggHtml(sugg, { motifRequired: true }); bindSugg(box); }
    else box.innerHTML = '<p class="small muted">Aucune correction à décider.</p>';
  }

  /* ---------- suggestion */
  function suggHtml(s, o) {
    o = o || {};
    var df = diff(s.original, s.proposed);
    var c = s.critic || {};
    var open = s.status === 'en_attente' || s.status === 'à_vérifier';
    var isText = s.op && s.op.type === 'replace' && s.op.pairs && s.op.pairs.length === 1 && s.proposed;
    return '<article class="sugg' + (S.sel === s.id ? ' sel' : '') + '" id="sg-' + s.id + '" data-sugg="' + s.id + '" data-block="' + esc(s.block_id) + '">' +
      '<header><div class="row">' + sevTag(s.severity) + '<span class="tag violet">' + esc(s.category) + '</span><span class="small muted">' + esc(s.agent) + ' · [' + esc(s.block_id) + '] · confiance ' + Math.round((s.confidence || 0) * 100) + ' %</span></div>' +
      '<div class="row">' + verdictTag(c.verdict) + '<span class="tag ' + (s.status === 'acceptée' ? 'ok' : s.status === 'à_vérifier' ? 'warn' : '') + '">' + esc(STATUT[s.status] || s.status) + '</span></div></header>' +
      '<div class="why">' + esc(s.explanation) + '</div>' +
      '<div class="diff"><div><span class="lbl">Original</span>' + (s.original ? df.a : '<i class="muted">—</i>') + '</div>' +
      '<div><span class="lbl">Proposition</span>' + (s.proposed ? df.b : '<i class="muted">(suppression)</i>') + '</div></div>' +
      (s.evidence || []).map(function (e) { return '<div class="preuve">Preuve <code>[' + esc(e.block_id) + ']</code> « ' + esc(e.text) + ' »</div>'; }).join('') +
      sourcesHtml(s.sources) +
      '<div class="critic" data-v="' + esc(c.verdict) + '"><b>Vérification du Critic :</b><ul>' + (c.reasons || []).map(function (r) { return '<li>' + esc(r) + '</li>'; }).join('') + '</ul></div>' +
      (s.decided_at ? '<div class="decided ' + esc(s.status) + '"><b>' + esc(STATUT[s.status]) + '</b> le ' + fmtDate(s.decided_at) + ' par ' + esc(s.decided_by) +
        (s.motif ? ' · motif : « ' + esc(s.motif) + ' »' : '') + (s.applied_version != null ? ' · version ' + s.applied_version : '') + '</div>' : '') +
      (open ? '<div class="decision">' +
        (isText ? '<button class="btn sm ghost" data-act="edit" type="button">✎ Modifier la proposition avant d\'accepter</button>' +
          '<div data-editbox ' + (S.editOpen[s.id] ? '' : 'hidden') + '><label>Texte qui sera appliqué</label><textarea data-proposed rows="3">' + esc(s.proposed) + '</textarea></div>' : '') +
        '<label for="m-' + s.id + '">Motif' + (o.motifRequired ? ' (obligatoire)' : ' (obligatoire pour refuser ou laisser à vérifier)') + '</label>' +
        '<textarea id="m-' + s.id + '" data-motif rows="1" placeholder="Pourquoi cette décision ?"></textarea>' +
        '<div class="row" style="margin-top:.5rem">' +
          '<button class="btn sm ok" data-act="accepter" type="button">✓ Accepter</button>' +
          '<button class="btn sm sec" data-act="refuser" type="button">✕ Refuser</button>' +
          (s.status !== 'à_vérifier' ? '<button class="btn sm warn" data-act="a_verifier" type="button">⚠ Laisser à vérifier</button>' : '') +
        '</div>' + (o.motifRequired ? '<input type="hidden" data-required value="1">' : '') + '</div>' : '') +
      '</article>';
  }

  function bindSugg(root) {
    $$('[data-sugg]', root).forEach(function (card) {
      var id = card.dataset.sugg;
      $$('[data-act]', card).forEach(function (b) {
        b.addEventListener('click', function (ev) {
          ev.stopPropagation();
          var act = b.dataset.act;
          if (act === 'edit') { var box = $('[data-editbox]', card); box.hidden = !box.hidden; S.editOpen[id] = !box.hidden; return; }
          var motif = $('[data-motif]', card).value.trim();
          var required = $('[data-required]', card);
          if ((act !== 'accepter' || required) && motif.length < 3) { toast('Indiquez un motif : il reste consultable dans le journal.', true); $('[data-motif]', card).focus(); return; }
          var body = { decision: act, motif: motif, actor: 'utilisateur' };
          var ed = $('[data-proposed]', card);
          if (ed && S.editOpen[id] && ed.value.trim()) body.proposed = ed.value.trim();
          b.disabled = true;
          api('/api/suggestions/' + id + '/decision', { method: 'POST', json: body }).then(function (s) {
            toast(act === 'accepter' ? 'Correction appliquée (version ' + s.applied_version + ')' : act === 'refuser' ? 'Suggestion refusée' : 'Laissée à vérifier');
            delete S.editOpen[id];
            reload();
          }).catch(function (e) { b.disabled = false; toast(e.message, true); });
        });
      });
    });
  }

  /* ---------- éditeur */
  function tabEditeur(el, d) {
    var all = d.suggestions;
    var counts = { en_attente: 0, 'acceptée': 0, 'refusée': 0, 'à_vérifier': 0 };
    all.forEach(function (s) { counts[s.status] = (counts[s.status] || 0) + 1; });
    var shown = all.filter(function (s) {
      if (S.filter === 'tout') return true;
      if (S.filter === 'risqué') return s.status === 'en_attente' && s.critic && s.critic.verdict === 'risqué';
      return s.status === S.filter;
    });
    var pendingBlocks = {};
    all.filter(function (s) { return s.status === 'en_attente'; }).forEach(function (s) { (pendingBlocks[s.block_id] = pendingBlocks[s.block_id] || []).push(s); });

    if (!d.run) { el.innerHTML = '<div class="card vide">Lancez d\'abord l\'analyse.<br><br><a class="btn" href="#/doc/' + d.id + '/analyse">Analyser</a></div>'; return; }

    el.innerHTML =
      '<div class="toolbar"><div class="filters row" role="group" aria-label="Filtrer">' +
        [['en_attente', 'En attente'], ['risqué', 'Risquées'], ['à_vérifier', 'À vérifier'], ['acceptée', 'Acceptées'], ['refusée', 'Refusées'], ['tout', 'Toutes']].map(function (f) {
          var n = f[0] === 'tout' ? all.length : f[0] === 'risqué' ? all.filter(function (s) { return s.status === 'en_attente' && s.critic && s.critic.verdict === 'risqué'; }).length : (counts[f[0]] || 0);
          return '<button type="button" data-f="' + f[0] + '" aria-pressed="' + (S.filter === f[0]) + '">' + f[1] + ' (' + n + ')</button>';
        }).join('') + '</div>' +
        '<span style="flex:1"></span>' +
        '<button class="btn sm sec" id="cmp" type="button">' + (S.compare ? 'Revenir à l\'éditeur' : 'Comparer original ↔ actuel') + '</button>' +
        (counts.en_attente ? '<input type="text" id="all-motif" value="Relecture validée" aria-label="Motif de l\'acceptation groupée" style="width:12rem;padding:.3rem .5rem">' +
          '<label class="small" style="margin:0;font-weight:500"><input type="checkbox" id="all-risky"> inclure les risquées</label>' +
          '<button class="btn sm" id="accept-all" type="button">Tout accepter</button>' : '') +
      '</div>' +
      (S.compare ? compareHtml(d) :
      '<div class="editor"><section class="card docview" aria-label="Document, version ' + d.current_version + '"><div class="small muted" style="margin-bottom:.4rem">Version ' + d.current_version + ' · cliquez sur un passage surligné</div>' +
        d.version.blocks.map(function (b) {
          var inner = esc(b.text);
          (pendingBlocks[b.id] || []).forEach(function (s) {
            if (b.type === 'table' || !s.original || s.op.type !== 'replace') return;
            var o = esc(s.original);
            var k = inner.indexOf(o);
            if (k >= 0) inner = inner.slice(0, k) + '<mark data-s="' + s.id + '" class="' + (S.sel === s.id ? 'sel' : '') + '">' + o + '</mark>' + inner.slice(k + o.length);
          });
          return blockHtml(b, inner, pendingBlocks[b.id] ? 'cible' : '');
        }).join('') + '</section>' +
        '<section aria-label="Suggestions">' + (shown.length ? shown.map(function (s) { return suggHtml(s); }).join('') :
          '<div class="card vide">Aucune suggestion dans ce filtre.' + (counts.en_attente === 0 ? '<br><br><a class="btn" href="#/doc/' + d.id + '/export">Voir la version finale et exporter</a>' : '') + '</div>') + '</section></div>');

    $$('[data-f]', el).forEach(function (b) { b.addEventListener('click', function () { S.filter = b.dataset.f; tabEditeur(el, d); }); });
    $('#cmp').addEventListener('click', function () { S.compare = !S.compare; tabEditeur(el, d); });
    var aa = $('#accept-all');
    if (aa) aa.addEventListener('click', function () {
      aa.disabled = true;
      api('/api/documents/' + d.id + '/accept-all', { method: 'POST', json: { motif: $('#all-motif').value || 'Acceptation groupée', actor: 'utilisateur', include_risky: $('#all-risky').checked } })
        .then(function (r) { toast(r.acceptees + ' acceptée(s)' + (r.ignorees_risquees ? ', ' + r.ignorees_risquees + ' risquée(s) laissée(s) en attente' : '') + (r.conflits.length ? ', ' + r.conflits.length + ' conflit(s)' : '')); reload(); })
        .catch(function (e) { aa.disabled = false; toast(e.message, true); });
    });
    bindSugg(el);
    $$('mark[data-s]', el).forEach(function (m) {
      m.addEventListener('click', function () { selectSugg(m.dataset.s, true); });
    });
    $$('.sugg', el).forEach(function (c) {
      c.addEventListener('click', function (ev) {
        if (/TEXTAREA|BUTTON|INPUT|A/.test(ev.target.tagName)) return;
        selectSugg(c.dataset.sugg, false);
      });
    });
  }
  function selectSugg(id, scrollCard) {
    S.sel = id;
    $$('.sugg').forEach(function (c) { c.classList.toggle('sel', c.dataset.sugg === id); });
    $$('mark[data-s]').forEach(function (m) { m.classList.toggle('sel', m.dataset.s === id); });
    var card = document.getElementById('sg-' + id);
    if (scrollCard && card) card.scrollIntoView({ behavior: 'smooth', block: 'center' });
    var bid = card && card.dataset.block, blk = bid && $('.docview [data-block="' + bid + '"]');
    if (!scrollCard && blk) blk.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  }

  function compareHtml(d) {
    var orig = d.original.blocks, cur = d.version.blocks;
    var curById = {}; cur.forEach(function (b) { curById[b.id] = b; });
    var origById = {}; orig.forEach(function (b) { origById[b.id] = b; });
    var left = orig.map(function (b) {
      var c = curById[b.id];
      if (!c) return blockHtml(b, esc(b.text), 'removed');
      if (c.text !== b.text && b.type !== 'table') return blockHtml(b, diff(b.text, c.text).a, 'changed');
      return blockHtml(b, esc(b.text), c.text !== b.text ? 'changed' : '');
    }).join('');
    var right = cur.map(function (b) {
      var o = origById[b.id];
      if (o && o.text !== b.text && b.type !== 'table') return blockHtml(b, diff(o.text, b.text).b, 'changed');
      return blockHtml(b, esc(b.text), o && o.text !== b.text ? 'changed' : '');
    }).join('');
    return '<div class="sidebyside docview" style="position:static;max-height:none"><section class="card"><div class="small muted">Version originale (v0)</div>' + left + '</section>' +
      '<section class="card"><div class="small muted">Version actuelle (v' + d.current_version + ')</div>' + right + '</section></div>';
  }

  /* ---------- chat */
  function tabChat(el, d) {
    var paras = d.version.blocks.filter(function (b) { return b.type === 'paragraph'; });
    el.innerHTML = '<div class="chat"><section class="card"><div class="messages" id="msgs"><div class="muted small">Chargement…</div></div>' +
      '<div class="quick">' + ['Améliore le ton de ce paragraphe.', 'Résume ce document en 10 lignes.', 'Identifie les contradictions.', 'Transforme ce texte en rapport professionnel.', 'Quels éléments sont manquants ?', 'Reformule sans changer le sens.']
        .map(function (q) { return '<button type="button" data-q="' + esc(q) + '">' + esc(q) + '</button>'; }).join('') + '</div>' +
      '<form class="composer" id="composer"><input type="text" id="q" placeholder="Posez une question ou demandez une modification…" aria-label="Message" autocomplete="off">' +
      '<button class="btn" type="submit">Envoyer</button></form></section>' +
      '<aside class="card para-pick"><b>Paragraphe ciblé</b><p class="small muted" style="margin:.2rem 0 .4rem">Pour « améliore », « reformule »… Les modifications deviennent des suggestions à valider.</p>' +
      paras.map(function (b) { return '<button type="button" data-pb="' + b.id + '" aria-pressed="' + (S.chatBlock === b.id) + '"><code>[' + b.id + ']</code> ' + esc(b.text.slice(0, 110)) + (b.text.length > 110 ? '…' : '') + '</button>'; }).join('') + '</aside></div>';
    var msgs = $('#msgs');
    function render(list) {
      msgs.innerHTML = list.length ? list.map(function (m) {
        return '<div class="msg ' + m.role + '">' + esc(m.content) + (m.sources && m.sources.length ? sourcesHtml(m.sources) : '') +
          (m.suggestion ? suggHtml(m.suggestion) : '') + '</div>';
      }).join('') : '<div class="muted small">Posez une question sur le document. L\'assistant s\'appuie sur l\'analyse, le document et la base documentaire.</div>';
      bindSugg(msgs);
      msgs.scrollTop = msgs.scrollHeight;
    }
    var history = [];
    api('/api/documents/' + d.id + '/chat').then(function (l) { history = l; render(history); });
    function send(text) {
      if (!text) return;
      history.push({ role: 'user', content: text }); render(history);
      history.push({ role: 'assistant', content: '…' }); render(history);
      api('/api/documents/' + d.id + '/chat', { method: 'POST', json: { message: text, block_id: S.chatBlock } }).then(function (m) {
        history[history.length - 1] = m; render(history);
      }).catch(function (e) { history[history.length - 1] = { role: 'assistant', content: 'Erreur : ' + e.message }; render(history); });
    }
    $('#composer').addEventListener('submit', function (ev) { ev.preventDefault(); var q = $('#q').value.trim(); $('#q').value = ''; send(q); });
    $$('[data-q]', el).forEach(function (b) { b.addEventListener('click', function () { send(b.dataset.q); }); });
    $$('[data-pb]', el).forEach(function (b) {
      b.addEventListener('click', function () {
        S.chatBlock = S.chatBlock === b.dataset.pb ? null : b.dataset.pb;
        $$('[data-pb]', el).forEach(function (x) { x.setAttribute('aria-pressed', String(x.dataset.pb === S.chatBlock)); });
      });
    });
  }

  /* ---------- historique */
  function tabHistorique(el, d) {
    el.innerHTML = '<div class="grid2"><section class="card"><h2 style="margin-top:0;font-size:1.1rem">Versions</h2><ul class="timeline" id="versions"></ul></section>' +
      '<section class="card"><h2 style="margin-top:0;font-size:1.1rem">Journal des décisions et actions</h2><div id="journal" class="small muted">Chargement…</div></section></div>' +
      '<section class="card" id="vprev" style="margin-top:1rem" hidden></section>';
    api('/api/documents/' + d.id + '/versions').then(function (vs) {
      $('#versions').innerHTML = vs.map(function (v) {
        return '<li><div class="vnum">v' + v.number + '</div><div><b>' + esc(v.label) + '</b><div class="small muted">' + fmtDate(v.created_at) + ' · ' + esc(v.author) +
          (v.suggestion_ids.length ? ' · ' + v.suggestion_ids.length + ' suggestion(s)' : '') + (v.number === d.current_version ? ' · <span class="tag ok">actuelle</span>' : '') + '</div></div>' +
          '<div class="row"><button class="btn sm sec" data-view="' + v.number + '" type="button">Voir</button>' +
          (v.number !== d.current_version ? '<button class="btn sm ghost" data-restore="' + v.number + '" type="button">Restaurer</button>' : '') + '</div></li>';
      }).join('');
      $$('[data-view]').forEach(function (b) {
        b.addEventListener('click', function () {
          var v = vs.filter(function (x) { return String(x.number) === b.dataset.view; })[0];
          var p = $('#vprev'); p.hidden = false;
          p.innerHTML = '<div class="row" style="justify-content:space-between"><h2 style="margin:0;font-size:1.1rem">Version ' + v.number + ' · ' + esc(v.label) + '</h2>' +
            '<a class="btn sm sec" href="/api/documents/' + d.id + '/export?format=md&version=' + v.number + '">Télécharger (.md)</a></div><div class="docview" style="position:static;max-height:none">' +
            v.blocks.map(function (bk) { return blockHtml(bk, esc(bk.text)); }).join('') + '</div>';
          p.scrollIntoView({ behavior: 'smooth' });
        });
      });
      $$('[data-restore]').forEach(function (b) {
        b.addEventListener('click', function () {
          api('/api/documents/' + d.id + '/versions/' + b.dataset.restore + '/restore', { method: 'POST', json: { actor: 'utilisateur' } })
            .then(function (nv) { toast('Version ' + b.dataset.restore + ' restaurée (nouvelle version ' + nv.number + ')'); reload(); });
        });
      });
    });
    api('/api/documents/' + d.id + '/journal').then(function (j) {
      $('#journal').innerHTML = '<table class="journal"><thead><tr><th>Date</th><th>Action</th><th>Détails</th><th>Par</th></tr></thead><tbody>' +
        j.map(function (e) {
          var x = e.details || {};
          var det = x.motif !== undefined || x.decision ? (esc(x.categorie || '') + (x.motif ? ' · motif : « ' + esc(x.motif) + ' »' : '') + (x.version != null ? ' · v' + x.version : '') +
            (x.acceptees != null ? x.acceptees + ' acceptée(s), ' + x.ignorees_risquees + ' risquée(s) ignorée(s)' : '') + (x.verdict_critic ? ' · Critic : ' + esc(x.verdict_critic) : ''))
            : Object.keys(x).map(function (k) { return esc(k) + ' : ' + esc(typeof x[k] === 'object' ? JSON.stringify(x[k]) : x[k]); }).join(' · ');
          return '<tr><td>' + fmtDate(e.at) + '</td><td><b>' + esc(e.action) + '</b></td><td>' + det + '</td><td>' + esc(e.actor) + '</td></tr>';
        }).join('') + '</tbody></table>';
    });
  }

  /* ---------- synthèse & export */
  function tabExport(el, d) {
    var syn = (d.run && d.run.result && d.run.result.synthesis) || null;
    var pending = d.suggestions.filter(function (s) { return s.status === 'en_attente'; }).length;
    function list(t, arr) { return '<h3>' + t + '</h3>' + (arr && arr.length ? '<ul>' + arr.map(function (x) { return '<li>' + esc(x) + '</li>'; }).join('') + '</ul>' : '<p class="muted small">Rien à signaler.</p>'); }
    el.innerHTML = '<div class="grid2"><section class="card synth">' +
        '<div class="row" style="justify-content:space-between"><h2 style="margin:0;font-size:1.1rem">Synthèse structurée</h2>' +
        (d.run && d.run.version_number !== d.current_version ? '<button class="btn sm sec" id="resyn" type="button">Mettre à jour (v' + d.current_version + ')</button>' : '') + '</div>' +
        (syn ? '<p class="small muted">Calculée sur la version ' + d.run.version_number + '.</p><h3>Résumé exécutif</h3><p>' + esc(syn.resume_executif) + '</p>' +
          list('Points clés', syn.points_cles) + list('Problèmes détectés', syn.problemes) + list('Informations manquantes', syn.informations_manquantes) + list('Recommandations', syn.recommandations)
          : '<p class="muted">Lancez l\'analyse pour obtenir la synthèse.</p>') + '</section>' +
      '<div><section class="card"><h2 style="margin-top:0;font-size:1.1rem">Exporter la version ' + d.current_version + '</h2>' +
        (pending ? '<p class="small" style="color:var(--warn)">⚠ ' + pending + ' suggestion(s) encore en attente : elles ne sont pas incluses. <a href="#/doc/' + d.id + '/editeur">Les traiter</a></p>' : '<p class="small muted">Toutes les suggestions ont été traitées.</p>') +
        '<div class="export-btns">' + [['pdf', 'PDF', 'Mise en page prête à imprimer'], ['docx', 'Word', 'Modifiable (.docx)'], ['md', 'Markdown', 'Texte structuré (.md)']].map(function (f) {
          return '<a class="card" href="/api/documents/' + d.id + '/export?format=' + f[0] + '" download><b>' + f[1] + '</b><span class="small muted">' + f[2] + '</span></a>';
        }).join('') + '</div></section>' +
      '<section class="card final" style="margin-top:1rem"><h2 style="margin-top:0;font-size:1.1rem">Version finale (approuvée)</h2><div class="docview" style="position:static;max-height:none">' +
        d.version.blocks.map(function (b) { return blockHtml(b, esc(b.text)); }).join('') + '</div></section></div></div>';
    var rs = $('#resyn');
    if (rs) rs.addEventListener('click', function () {
      api('/api/documents/' + d.id + '/analyze', { method: 'POST' }).then(function () { location.hash = '#/doc/' + d.id + '/analyse'; });
    });
  }

  /* ------------------------------------------------------------ démarrage */
  document.getElementById('theme-toggle').addEventListener('click', function () {
    var t = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
    document.documentElement.dataset.theme = t;
    try { localStorage.setItem('docagent-theme', t); } catch (e) { /* stockage indisponible */ }
  });
  api('/api/config').then(function (c) {
    S.config = c;
    $('#mode-badge').textContent = c.mode === 'llm' ? 'LLM · ' + c.model : 'Mode démo · sans clé API';
    route();
  }).catch(function () { $('#mode-badge').textContent = 'API injoignable'; route(); });
})();
