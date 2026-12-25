(function (global) {
  'use strict';

  var STORAGE_KEY = 'roshi-tyler-site-lang';
  var SUPPORTED_LOCALES = ['en', 'es', 'fr', 'de', 'pt', 'ar', 'zh', 'ja', 'hi', 'vi'];
  var RTL_LOCALES = new Set(['ar']);
  var LOCALE_LABELS = {
    en: 'English',
    es: 'Español',
    fr: 'Français',
    de: 'Deutsch',
    pt: 'Português',
    ar: 'العربية',
    zh: '中文',
    ja: '日本語',
    hi: 'हिन्दी',
    vi: 'Tiếng Việt',
  };

  var I18N = {
    en: {
      skip_to_content: 'Skip to main content',
      lang_label: 'Select language',
      nav_overview: 'Overview',
      nav_filing: 'Filing & eService',
      nav_monitoring: 'Monitoring & OCR',
      nav_tools: 'MCP Tools',
      nav_cli: 'CLI & Hosts',
      nav_security: 'Security & Policy',
      nav_github: 'GitHub ↗',
      tool_filter_label: 'Filter MCP tools',
      tool_filter_placeholder: 'Filter 37 tools by name, envelope, ROA, OCR, or safety…',
    },
    es: {
      skip_to_content: 'Saltar al contenido principal',
      lang_label: 'Seleccionar idioma',
      nav_overview: 'Resumen',
      nav_filing: 'Presentación y eService',
      nav_monitoring: 'Monitoreo y OCR',
      nav_tools: 'Herramientas MCP',
      nav_cli: 'CLI y Clientes',
      nav_security: 'Seguridad y Política',
      nav_github: 'GitHub ↗',
      tool_filter_label: 'Filtrar herramientas MCP',
      tool_filter_placeholder: 'Filtrar 37 herramientas por nombre, sobre, ROA, OCR o seguridad…',
    },
    fr: {
      skip_to_content: 'Aller au contenu principal',
      lang_label: 'Choisir la langue',
      nav_overview: 'Aperçu',
      nav_filing: 'Dépôt et eService',
      nav_monitoring: 'Suivi et OCR',
      nav_tools: 'Outils MCP',
      nav_cli: 'CLI et Hôtes',
      nav_security: 'Sécurité et Politique',
      nav_github: 'GitHub ↗',
      tool_filter_label: 'Filtrer les outils MCP',
      tool_filter_placeholder: 'Filtrer les 37 outils par nom, enveloppe, OCR ou sécurité…',
    },
    de: {
      skip_to_content: 'Zum Hauptinhalt springen',
      lang_label: 'Sprache wählen',
      nav_overview: 'Übersicht',
      nav_filing: 'Einreichung & eService',
      nav_monitoring: 'Überwachung & OCR',
      nav_tools: 'MCP-Werkzeuge',
      nav_cli: 'CLI & Clients',
      nav_security: 'Sicherheit & Richtlinie',
      nav_github: 'GitHub ↗',
      tool_filter_label: 'MCP-Werkzeuge filtern',
      tool_filter_placeholder: '37 Werkzeuge nach Name, Umschlag, OCR oder Sicherheit filtern…',
    },
    pt: {
      skip_to_content: 'Ir para o conteúdo principal',
      lang_label: 'Selecionar idioma',
      nav_overview: 'Visão Geral',
      nav_filing: 'Peticionamento e eService',
      nav_monitoring: 'Monitoramento e OCR',
      nav_tools: 'Ferramentas MCP',
      nav_cli: 'CLI e Hosts',
      nav_security: 'Segurança e Política',
      nav_github: 'GitHub ↗',
      tool_filter_label: 'Filtrar ferramentas MCP',
      tool_filter_placeholder: 'Filtrar 37 ferramentas por nome, envelope, OCR ou segurança…',
    },
    ar: {
      skip_to_content: 'التخطي إلى المحتوى الرئيسي',
      lang_label: 'اختر اللغة',
      nav_overview: 'نظرة عامة',
      nav_filing: 'التقديم والخدمة الإلكترونية',
      nav_monitoring: 'المراقبة وOCR',
      nav_tools: 'أدوات MCP',
      nav_cli: 'واجهة الأوامر والعملاء',
      nav_security: 'الأمان والسياسة',
      nav_github: 'GitHub ↗',
      tool_filter_label: 'تصفية أدوات MCP',
      tool_filter_placeholder: 'تصفية 37 أداة حسب الاسم أو الملف أو OCR أو الأمان…',
    },
    zh: {
      skip_to_content: '跳至主要内容',
      lang_label: '选择语言',
      nav_overview: '概览',
      nav_filing: '电子递交与送达',
      nav_monitoring: '监控与 OCR',
      nav_tools: 'MCP 工具',
      nav_cli: '命令行与客户端',
      nav_security: '安全与策略',
      nav_github: 'GitHub ↗',
      tool_filter_label: '筛选 MCP 工具',
      tool_filter_placeholder: '按名称、案卷、OCR 或安全功能筛选 37 个工具…',
    },
    ja: {
      skip_to_content: 'メインコンテンツへスキップ',
      lang_label: '言語を選択',
      nav_overview: '概要',
      nav_filing: '電子申立・eService',
      nav_monitoring: '監視と OCR',
      nav_tools: 'MCP ツール',
      nav_cli: 'CLI とホスト',
      nav_security: 'セキュリティとポリシー',
      nav_github: 'GitHub ↗',
      tool_filter_label: 'MCP ツールを絞り込む',
      tool_filter_placeholder: '名前・封筒・OCR・セキュリティで 37 ツールを絞り込む…',
    },
    hi: {
      skip_to_content: 'मुख्य सामग्री पर जाएँ',
      lang_label: 'भाषा चुनें',
      nav_overview: 'सारांश',
      nav_filing: 'फाइलिंग और eService',
      nav_monitoring: 'मॉनिटरिंग और OCR',
      nav_tools: 'MCP टूल्स',
      nav_cli: 'CLI और होस्ट',
      nav_security: 'सुरक्षा और नीति',
      nav_github: 'GitHub ↗',
      tool_filter_label: 'MCP टूल्स फ़िल्टर करें',
      tool_filter_placeholder: 'नाम, एन्वलप, OCR या सुरक्षा द्वारा 37 टूल्स फ़िल्टर करें…',
    },
    vi: {
      skip_to_content: 'Chuyển đến nội dung chính',
      lang_label: 'Chọn ngôn ngữ',
      nav_overview: 'Tổng quan',
      nav_filing: 'Nộp hồ sơ & eService',
      nav_monitoring: 'Theo dõi & OCR',
      nav_tools: 'Công cụ MCP',
      nav_cli: 'CLI & Máy chủ',
      nav_security: 'Bảo mật & Chính sách',
      nav_github: 'GitHub ↗',
      tool_filter_label: 'Lọc công cụ MCP',
      tool_filter_placeholder: 'Lọc 37 công cụ theo tên, hồ sơ, OCR hoặc bảo mật…',
    },
  };

  function normalizeLocaleTag(tag) {
    if (!tag || typeof tag !== 'string') return '';
    var cleaned = tag.trim().replace(/_/g, '-');
    if (!cleaned) return '';
    try {
      if (typeof Intl !== 'undefined' && typeof Intl.Locale === 'function') {
        var loc = new Intl.Locale(cleaned);
        var base = String(loc.language || '').toLowerCase();
        if (SUPPORTED_LOCALES.indexOf(base) !== -1) return base;
      }
    } catch (_) {}
    var fallback = cleaned.split('-')[0].toLowerCase();
    return SUPPORTED_LOCALES.indexOf(fallback) !== -1 ? fallback : '';
  }

  function resolveInitialLocale(opts) {
    opts = opts || {};
    try {
      if (opts.search && typeof URLSearchParams === 'function') {
        var qp = new URLSearchParams(opts.search).get('lang');
        var qNorm = normalizeLocaleTag(qp);
        if (qNorm) return qNorm;
      }
    } catch (_) {}
    var sNorm = normalizeLocaleTag(opts.storageLang);
    if (sNorm) return sNorm;
    var langs = Array.isArray(opts.navigatorLanguages) ? opts.navigatorLanguages : [];
    for (var i = 0; i < langs.length; i += 1) {
      var n = normalizeLocaleTag(langs[i]);
      if (n) return n;
    }
    return 'en';
  }

  function getBrowserLanguages() {
    if (typeof navigator === 'undefined') return ['en'];
    var list = [];
    if (Array.isArray(navigator.languages)) {
      list = list.concat(navigator.languages);
    }
    if (navigator.language) {
      list.push(navigator.language);
    }
    return list;
  }

  function ensureLiveAnnouncer(doc) {
    var existing = doc.getElementById('site-i18n-status');
    if (existing) return existing;
    var el = doc.createElement('span');
    el.id = 'site-i18n-status';
    el.className = 'sr-only';
    el.setAttribute('aria-live', 'polite');
    el.setAttribute('role', 'status');
    if (doc.body) doc.body.appendChild(el);
    return el;
  }

  function ensureLangSwitcher(doc, currentLocale, onChange) {
    var header = doc.querySelector('header.topbar');
    if (!header) return null;
    var select = doc.getElementById('site-lang-select');
    if (!select) {
      var wrap = doc.createElement('div');
      wrap.className = 'site-lang-bar';
      var lbl = doc.createElement('label');
      lbl.setAttribute('for', 'site-lang-select');
      lbl.className = 'sr-only';
      lbl.setAttribute('data-i18n', 'lang_label');
      lbl.textContent = I18N[currentLocale].lang_label;

      select = doc.createElement('select');
      select.id = 'site-lang-select';
      select.className = 'site-lang-select';
      select.setAttribute('aria-label', I18N[currentLocale].lang_label);

      for (var i = 0; i < SUPPORTED_LOCALES.length; i += 1) {
        var code = SUPPORTED_LOCALES[i];
        var opt = doc.createElement('option');
        opt.value = code;
        opt.textContent = LOCALE_LABELS[code] || code.toUpperCase();
        select.appendChild(opt);
      }

      wrap.appendChild(lbl);
      wrap.appendChild(select);
      header.appendChild(wrap);
      select.addEventListener('change', function () {
        onChange(select.value);
      });
    }
    select.value = currentLocale;
    return select;
  }

  function applyLocale(doc, locale, announce) {
    var safeLocale = normalizeLocaleTag(locale) || 'en';
    var dict = I18N[safeLocale] || I18N.en;
    doc.documentElement.lang = safeLocale;
    doc.documentElement.dir = RTL_LOCALES.has(safeLocale) ? 'rtl' : 'ltr';

    var nodes = doc.querySelectorAll('[data-i18n]');
    for (var i = 0; i < nodes.length; i += 1) {
      var node = nodes[i];
      var key = node.getAttribute('data-i18n');
      if (key && dict[key]) {
        node.textContent = dict[key];
      }
    }

    var placeholders = doc.querySelectorAll('[data-i18n-placeholder]');
    for (var j = 0; j < placeholders.length; j += 1) {
      var pNode = placeholders[j];
      var pKey = pNode.getAttribute('data-i18n-placeholder');
      if (pKey && dict[pKey]) {
        pNode.setAttribute('placeholder', dict[pKey]);
      }
    }

    var select = doc.getElementById('site-lang-select');
    if (select) {
      select.value = safeLocale;
      select.setAttribute('aria-label', dict.lang_label || 'Select language');
    }

    if (announce) {
      var statusEl = ensureLiveAnnouncer(doc);
      if (statusEl) {
        statusEl.textContent = (LOCALE_LABELS[safeLocale] || safeLocale) + ' (' + safeLocale + ')';
      }
    }
    return safeLocale;
  }

  function initSiteI18n() {
    if (typeof document === 'undefined' || typeof window === 'undefined') return;
    var stored = '';
    try { stored = window.localStorage.getItem(STORAGE_KEY) || ''; } catch (_) {}
    var initial = resolveInitialLocale({
      search: window.location ? window.location.search : '',
      storageLang: stored,
      navigatorLanguages: getBrowserLanguages(),
    });
    ensureLangSwitcher(document, initial, function (nextLocale) {
      var chosen = applyLocale(document, nextLocale, true);
      try { window.localStorage.setItem(STORAGE_KEY, chosen); } catch (_) {}
    });
    applyLocale(document, initial, false);
  }

  global.RoshiTylerSiteI18n = {
    SUPPORTED_LOCALES: SUPPORTED_LOCALES.slice(),
    RTL_LOCALES: ['ar'],
    normalizeLocaleTag: normalizeLocaleTag,
    resolveInitialLocale: resolveInitialLocale,
  };

  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', initSiteI18n);
    } else {
      initSiteI18n();
    }
  }
})(typeof globalThis !== 'undefined' ? globalThis : window);
