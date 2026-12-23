import { readFileSync } from 'node:fs';
import assert from 'node:assert/strict';

const checkEnv = (name) => {
  const value = process.env[name];
  if (!value) {
    console.error(`Error: Environment variable ${name} is missing.`);
    process.exit(1);
  }
  return value;
};

// CMS terms are here because the "headless cms" search is otherwise pointless:
// a Contentful/Strapi posting need not mention react or frontend, and this
// list is an AND-gate on the description.
const INCLUDE_KEYWORDS = ['react', 'next.js', 'nextjs', 'typescript', 'frontend', 'front-end', 'tailwind', 'vue', 'angular', 'cms', 'contentful', 'strapi'];
// No description (LinkedIn blocked the detail request): judge on the title
// alone, flagged so the job is checked by hand. Same keywords plus generic
// frontend titles that a description would normally confirm.
const TITLE_ONLY_KEYWORDS = [...INCLUDE_KEYWORDS, 'javascript', 'web developer', 'web engineer', 'ui developer', 'ui engineer'];
const NO_DESC_FLAG = 'no description (LinkedIn blocked it) - title match only, check the posting';
const BACKEND_KEYWORDS = ['java', 'c++', 'c#', '.net', 'django', 'spring', 'ruby', 'php', 'rust', 'golang'];
// STACK REJECT: genuinely different platforms that pass the include gate (they
// mention "frontend"/"typescript") but aren't Next.js/React/TS work. Title match
// rejects outright; a description match rejects only when the core stack is absent.
const PLATFORM_RE = /\b(?:salesforce|sap|magento|microsoft dynamics|dynamics 365|sitecore|adobe experience manager|aem)\b/i;
// WordPress/PHP only when it's the whole job: rejected only if React/Next/TS appear nowhere.
const PHP_ONLY_RE = /\b(?:wordpress|php)\b/i;
const CORE_STACK_RE = /\b(?:react|next\.?js|typescript)\b/i;
// Transferable frameworks: never rejected, only flagged as a mild negative for ranking.
const ALT_FRAMEWORK_RE = /\b(?:angular|vue(?:\.?js)?|svelte(?:kit)?)\b/i;
const REACT_RE = /\b(?:react|next\.?js)\b/i;
const CSV_FIELDS = ['title', 'companyName', 'location', 'employmentType', 'seniorityLevel', 'postedAt', 'salary', 'descriptionText', 'link', 'applyUrl', 'companyLinkedinUrl', 'applicantsCount', 'flags'];

const dedupeById = (items) => {
  const seen = new Set();
  return items.filter((it) => {
    if (it.id == null) return true;
    if (seen.has(it.id)) return false;
    seen.add(it.id);
    return true;
  });
};

// Country of a location string: its last comma segment, as an ISO code. JobSpy
// already ends in one ("Home Office, DE"); Google Jobs spells the name out.
const COUNTRY_CODES = {
  germany: 'de', deutschland: 'de', netherlands: 'nl', 'the netherlands': 'nl', nederland: 'nl',
  sweden: 'se', denmark: 'dk', finland: 'fi', norway: 'no', austria: 'at', 'österreich': 'at',
  estonia: 'ee', latvia: 'lv', lithuania: 'lt', czechia: 'cz', 'czech republic': 'cz', poland: 'pl',
  switzerland: 'ch', belgium: 'be', ireland: 'ie', italy: 'it', hungary: 'hu', france: 'fr', spain: 'es',
};
const countryOf = (loc) => {
  const last = (loc || '').split(',').pop().trim().toLowerCase();
  return /^[a-z]{2}$/.test(last) ? last : COUNTRY_CODES[last] || '';
};

// Same posting listed once per city by the city-split queries: collapse on
// title+company+country, keeping every location in the one field ("Berlin | Munich").
// Same title in two countries stays two rows (likely different roles and salary
// bands). Rows with no company or no recognizable country never merge.
const dedupeByTitleCompany = (items) => {
  const norm = (v) => (v || '').toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim();
  const byKey = new Map();
  for (const it of items) {
    const company = norm(it.companyName);
    const country = countryOf(it.location);
    const key = company && country && `${norm(it.title)}|${company}|${country}`;
    const first = key && byKey.get(key);
    if (!first) { if (key) byKey.set(key, it); else byKey.set(Symbol(), it); continue; }
    const locs = new Set((first.location || '').split(' | ').filter(Boolean));
    if (it.location && !locs.has(it.location)) first.location = [...locs, it.location].join(' | ');
  }
  return [...byKey.values()];
};

const stackReject = (job) => {
  const title = job.title || '';
  const desc = job.descriptionText || '';
  const t = title.match(PLATFORM_RE);
  if (t) return `title:${t[0]}`;
  if (CORE_STACK_RE.test(`${title} ${desc}`)) return '';
  const d = desc.match(PLATFORM_RE) || `${title} ${desc}`.match(PHP_ONLY_RE);
  return d ? `no-core-stack:${d[0]}` : '';
};

// LANGUAGE REJECT, two independent rules:
//  1. The description is predominantly German, Dutch, Polish or Czech, by
//     stopword ratio against English. An all-German ad is German-required in
//     practice, whether or not it says so.
//  2. An explicit requirement phrase, but only in a requirements context: under a
//     requirements heading ("Dein Profil", "Requirements", "Wymagania"...) or in a
//     sentence that itself reads as a requirement ("Kenntnisse", "C1", "required").
//     Benefit lines ("Deutschlandticket", "Deutschkurs") are neither. Optional
//     wording in the same sentence ("... is a plus", "von Vorteil") or a
//     nice-to-have section is the carve-out.
const L = String.raw`\p{L}`;
// `~` in a pattern means "any further letters" (keeps the lists free of escapes).
const words = (list) =>
  new RegExp(list.map((p) => String.raw`(?<!${L})(?:${p.replaceAll('~', String.raw`${L}*`)})(?!${L})`).join('|'), 'iu');

const STOPWORDS = {
  english: 'the and of to you with for are our we will your this from have that be as an at on or',
  // Words shared with Swedish/Norwegian/Danish (du, den, dem, en, er) are left out on purpose:
  // a Scandinavian ad must not score as German or Dutch.
  German: 'und der die das mit für ist sind wir dein deine dich dir ein eine zu von auf bei uns nicht auch oder im',
  Dutch: 'het een van jij met voor zijn bij ons onze naar niet ook wordt jouw wij bent',
  Polish: 'się jest oraz dla że nie przez lub będzie który która które jako oraz twoje nasz naszej',
  Czech: 'je se pro že jsou ve nebo jako bude který která také jsme naše vás při',
};
const STOPSETS = Object.fromEntries(Object.entries(STOPWORDS).map(([k, v]) => [k, new Set(v.split(' '))]));
// ponytail: stopword counting, not a language model. Threshold tuned on the
// 2026-09-19 merged CSV; swap in a real detector if bilingual ads misfire.
const MIN_LOCAL_SHARE = 0.6; // local-language stopwords / (local + English)
const MIN_LOCAL_HITS = 15; // too few stopwords to judge -> never rejects
const writtenIn = (text) => {
  const hits = Object.fromEntries(Object.keys(STOPSETS).map((k) => [k, 0]));
  for (const w of text.toLowerCase().match(/\p{L}+/gu) || [])
    for (const [k, set] of Object.entries(STOPSETS)) if (set.has(w)) hits[k]++;
  const [lang, n] = Object.entries(hits).filter(([k]) => k !== 'english').sort((a, b) => b[1] - a[1])[0];
  return n >= MIN_LOCAL_HITS && n / (n + hits.english) >= MIN_LOCAL_SHARE ? lang : '';
};

const REQUIRED_LANGUAGE_RE = words([
  'deutsch-?kenntniss~', 'verhandlungssicher~', 'sehr gute~ deutsch~',
  'flie(?:ß|ss)end~ deutsch~', 'muttersprach~',
  'nederlands', 'svenska', 'norsk', 'dansk',
  '(?:fluent|native|business[- ]level|proficient|professional)~(?: ~)? +(?:german|dutch|swedish|norwegian|danish|polish|czech)',
  '(?:biegł~ )?znajomoś~ (?:języka )?polskiego', 'język~ polsk~',
  'znalost~ češtiny', 'česk~ jazyk~',
]);
const OPTIONAL_LANGUAGE_RE = words([
  'plus', 'nice[- ]to[- ]have', 'advantage~', 'bonus', 'preferred', 'beneficial', 'desirable', 'optional',
  'not (?:a )?(?:must|required|necessary)', 'von vorteil', 'wünschenswert', 'pluspunkt', 'nicht (?:zwingend )?erforderlich',
  'pré', 'pluspunt', 'meriterande', 'meriterende', 'fördel', 'fordel', 'mile widzian~', 'atutem', 'výhodou',
]);
// A sentence that reads as a requirement on its own.
const REQUIREMENT_CUE_RE = words([
  // No phrase from REQUIRED_LANGUAGE_RE vouches for itself here, except the
  // "-kenntnisse" noun, which only ever appears as a requirement.
  '~kenntniss~', 'sprache~',
  'mindestens', 'voraussetzung', 'vorausgesetzt', 'erforderlich', 'beherrschst', 'sprichst', 'verfügst', 'besitzt', 'niveau',
  '[abc][12]', 'required?', 'requirements?', 'must', 'essential', 'mandatory', 'fluent~', 'native', 'proficien~', 'languages?',
  'vereist~', 'beheers~', 'vloeiend', 'spreekt', 'vaardigheden',
  'kräver', 'krav~', 'behärskar', 'kunskaper', 'flytande', 'förmåga', 'forutsetning', 'må kunne', 'kunnskap~', 'arbeidsspråk',
  'fremstillingsevne', 'kommunikasjon', 'skriver',
  'znajomoś~', 'wymag~', 'biegł~', 'znalost~', 'požad~', 'nutn~', 'plynul~',
]);
// Section headings: requirement sections switch the context on, anything else off.
const REQUIREMENT_HEADING_RE = words([
  'profil~', 'profile', 'requirements?', 'qualifications?', 'qualifikation~', 'anforderung~', 'mitbringst',
  'about you', 'you bring', 'you have', 'looking for', 'required', 'must[- ]haves?', 'skills', 'what we expect',
  'sprach~', 'languages?', 'wat breng', 'wat vragen', 'functie-eisen', 'wie ben', 'wat wij vragen',
  'om dig', 'kvalifikationer', 'vi söker', 'du har', 'krav', 'kvalifikasjoner', 'vi ser etter', 'vi forventer', 'kompetencer',
  'wymagania', 'oczekujemy', 'wymagamy', 'požadujeme', 'požadavky', 'očekáváme',
]);
// Sections that can never carry a hard requirement: nice-to-have and benefits.
const NO_REQUIREMENT_HEADING_RE = words([
  'nice[- ]to[- ]have', 'preferred', 'bonus', 'plus', 'meriterande', 'von vorteil', 'mile widziane',
  'benefits?', 'perks', 'we offer', 'what we offer', 'wir bieten', 'was wir~ bieten', 'wat bieden', 'wij bieden',
  'oferujemy', 'nabízíme', 'vi erbjuder', 'vi tilbyr', 'vi tilbyder',
]);
const isHeading = (line) => line.length < 70 && (/^\*\*.*\*\*:?$/.test(line) || /^#+ /.test(line) || /:$/.test(line));

const phraseReject = (desc) => {
  let section = 'neutral'; // 'required' | 'none' (nice-to-have/benefits) | 'neutral' (anything else)
  for (const raw of desc.split('\n')) {
    const line = raw.trim();
    if (isHeading(line)) {
      section = NO_REQUIREMENT_HEADING_RE.test(line) ? 'none' : REQUIREMENT_HEADING_RE.test(line) ? 'required' : 'neutral';
      continue;
    }
    if (section === 'none') continue;
    for (const sentence of line.split(/[.!?;•]+/)) {
      const m = sentence.match(REQUIRED_LANGUAGE_RE);
      if (m && !OPTIONAL_LANGUAGE_RE.test(sentence) && (section === 'required' || REQUIREMENT_CUE_RE.test(sentence))) return m[0];
    }
  }
  return '';
};

const languageReject = ({ descriptionText = '' }) => {
  const lang = writtenIn(descriptionText);
  return lang ? `written in ${lang}` : phraseReject(descriptionText);
};

// ponytail: substring contains (not word-boundary) per spec. "java" can match "javascript",
// but inclusion is checked first so a JS+React job is kept regardless.
const containsAny = (text, keywords) => {
  const lower = text.toLowerCase();
  return keywords.some((k) => lower.includes(k));
};

// 'javascript' contains 'java': strip it first, or every JavaScript role whose
// title and description both say so reads as a Java backend job.
const hasBackend = (text) => containsAny(text.replace(/javascript/gi, ''), BACKEND_KEYWORDS);

// share of characters outside latin letters/digits/common punctuation
const nonLatinRatio = (text) => {
  if (!text) return 0;
  const nonLatin = text.replace(/[a-zA-Z0-9\s.,;:!?'"()\-_/\\@#%&*+=<>[\]{}|~`$^]/g, '');
  return nonLatin.length / text.length;
};

// Informative flags, surfaced as a CSV column for manual judgment - never an
// exclusion. Generic "ASAP" / "immediate start" / "urgently hiring" is recruiter
// urgency, not a hard candidate constraint, and is deliberately NOT matched.
const FLAG_RULES = [
  [/\bmust (?:be able to )?start (?:by|before|no later than|on)\b|start(?:ing)? date[^.]{0,40}\b(?:non-negotiable|fixed|mandatory|no exceptions)\b/i,
    'hard start date'],
  [/\b(?:fixed[- ]term|temporary|temp|interim|maternity cover|\d+[- ](?:week|month)s? (?:contract|assignment|position|role))\b/i,
    'short fixed-term/temp/contract'],
  [/\b(?:must|need to|required to|should) (?:already |currently )?(?:reside|be (?:located|based|living|residing|resident))\b|\b(?:already|currently) (?:reside|based|located|living|residing) in\b|\bresidents? of [\w ]+ only\b/i,
    'must already reside in country (usually visa-sponsorship avoidance; N/A for EU citizen, judge manually)'],
];
// Mild negative: the role is Angular/Vue/Svelte-led (in the title, or in a
// description that never mentions React/Next). Transferable, so rank lower, don't drop.
const altFrameworkFlag = ({ title = '', descriptionText = '' }) => {
  const m = title.match(ALT_FRAMEWORK_RE) || (!REACT_RE.test(descriptionText) && descriptionText.match(ALT_FRAMEWORK_RE));
  // Canonical name, not the posting's spelling ("Vue.JS", "sveltekit"): the scoring
  // prompt keys on "Angular", "Vue" or "Svelte".
  const name = m && ['Angular', 'Vue', 'Svelte'].find((n) => m[0].toLowerCase().startsWith(n.toLowerCase()));
  return m ? `${name}-led, not React (transferable, mild negative)` : '';
};
const flagsFor = (job) =>
  [...FLAG_RULES.filter(([re]) => re.test(`${job.title || ''} ${job.descriptionText || ''}`)).map(([, reason]) => reason),
    altFrameworkFlag(job), (job.descriptionText || '').trim() ? '' : NO_DESC_FLAG].filter(Boolean).join('; ');

const passesFilter = (job) => {
  const desc = job.descriptionText || '';
  const title = job.title || '';
  if (nonLatinRatio(title) > 0.25 || nonLatinRatio(desc) > 0.25) return false;
  if (!desc.trim()) return containsAny(title, TITLE_ONLY_KEYWORDS) && !hasBackend(title);
  const hasInclude = containsAny(desc, INCLUDE_KEYWORDS);
  if (!hasInclude) return false; // FRONTEND INCLUSION
  // BACKEND EXCLUSION: drop only when both desc and title mention a backend keyword
  // (title match confirms it's a backend role, not a passing mention).
  if (hasBackend(desc) && hasBackend(title)) return false;
  return true;
};

const csvEscape = (value) => {
  const s = value == null ? '' : String(value);
  return /[",\n\r]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
};

const toCsv = (items) =>
  [CSV_FIELDS.join(','), ...items.map((it) => CSV_FIELDS.map((f) => csvEscape(it[f])).join(','))].join('\n');

// Hosted runners occasionally time out connecting to api.telegram.org
// (2026-12-13: ETIMEDOUT on the merged CSV, after every scrape had succeeded).
// A network error is retried; an HTTP error response is not, so a bad token or
// chat id still fails fast. A body is rebuilt per attempt via the factory.
async function telegramFetch(url, makeInit, attempts = 4) {
  for (let i = 1; ; i++) {
    try {
      return await fetch(url, makeInit());
    } catch (err) {
      if (i >= attempts) throw err;
      console.warn(`Telegram request failed (${err.cause?.code || err.message}), retry ${i}/${attempts - 1}`);
      await new Promise((r) => setTimeout(r, 5000 * i));
    }
  }
}

async function sendTelegramMessage(token, chatId, text) {
  const res = await telegramFetch(`https://api.telegram.org/bot${token}/sendMessage`, () => ({
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ chat_id: chatId, text, parse_mode: 'Markdown' })
  }));
  if (!res.ok) throw new Error(`Telegram: ${res.status} ${await res.text()}`);
}

async function sendTelegramDocument(token, chatId, buffer, filename, caption) {
  const form = () => {
    const formData = new FormData();
    formData.append('chat_id', chatId);
    formData.append('document', new Blob([buffer]), filename);
    if (caption) formData.append('caption', caption);
    return formData;
  };
  const res = await telegramFetch(`https://api.telegram.org/bot${token}/sendDocument`, () => ({
    method: 'POST',
    body: form()
  }));
  if (!res.ok) throw new Error(`Telegram: ${res.status} ${await res.text()}`);
}

// Shared tail of every pipeline: the scrapers write a jobs.json-shaped file
// (companyName, descriptionText, link, ...) and this filters, CSVs and sends it.
function loadJobs() {
  const inputFile = process.argv[2];
  if (!inputFile) {
    console.error('usage: node index.js <jobs.json>');
    process.exit(1);
  }
  console.log(`Reading pre-scraped jobs from ${inputFile}...`);
  return JSON.parse(readFileSync(inputFile, 'utf-8'));
}

function selfCheck() {
  const f = (d) => flagsFor({ title: '', descriptionText: d });
  assert.match(f('Must start by 1 October 2026, no exceptions.'), /hard start date/);
  assert.match(f('Start date is non-negotiable.'), /hard start date/);
  assert.match(f('6-month contract, on-site in Berlin.'), /fixed-term/);
  assert.match(f('Fixed-term role covering maternity leave.'), /fixed-term/);
  assert.match(f('Candidates must already reside in Germany.'), /reside in country/);
  assert.match(f('You are currently based in the Netherlands.'), /reside in country/);
  assert.equal(f('Immediate start! ASAP. We are urgently hiring.'), '', 'urgency words must not flag');
  assert.equal(f('We use a template engine and a Contentful CMS.'), '', 'temp must not match template');
  assert.equal(f('Start date flexible.'), '');
  assert.ok(passesFilter({ title: 'Frontend dev', descriptionText: 'react, must start by Monday, no exceptions' }),
    'flags must never exclude');

  const sf = (loc, id) => ({ id, title: 'Frontend Developer', companyName: 'Salesforce, Inc.', location: loc });
  const c = dedupeByTitleCompany([sf('Berlin, Germany', 1), sf('Munich, DE', 2), sf('Berlin, Germany', 3),
    sf('Warsaw, Poland', 4), sf('Remote', 5), sf('Remote', 6),
    { id: 7, title: 'Frontend Developer', companyName: '', location: 'Berlin, DE' },
    { id: 8, title: 'Frontend Developer', companyName: '', location: 'Berlin, DE' }]);
  assert.deepEqual(c.map((j) => j.id), [1, 4, 5, 6, 7, 8],
    'same country collapses; other country, unknown country or empty company never merges');
  assert.equal(c[0].location, 'Berlin, Germany | Munich, DE');
  assert.equal(countryOf('Home Office, DE'), countryOf('DE'));

  assert.equal(stackReject({ title: 'Salesforce Commerce Cloud Developer', descriptionText: 'react' }), 'title:Salesforce');
  assert.equal(stackReject({ title: 'Frontend Developer', descriptionText: 'Magento 2 storefronts' }), 'no-core-stack:Magento');
  assert.equal(stackReject({ title: 'Sitecore Frontend Developer', descriptionText: 'React' }), 'title:Sitecore');
  assert.equal(stackReject({ title: 'Frontend Developer', descriptionText: 'Build AEM components' }), 'no-core-stack:AEM');
  assert.equal(stackReject({ title: 'WordPress Developer', descriptionText: 'themes and plugins in PHP' }), 'no-core-stack:WordPress');
  assert.equal(stackReject({ title: 'WordPress Developer', descriptionText: 'headless WordPress + Next.js' }), '',
    'WordPress with the core stack is not PHP-only');
  assert.equal(stackReject({ title: 'Frontend Developer', descriptionText: 'React + TypeScript; Magento backend' }), '',
    'core stack present: a passing platform mention must not reject');
  for (const title of ['Chapter Lead TypeScript/Angular', 'Vue.js Developer', 'SvelteKit Engineer', 'C++/Qt UI Developer'])
    assert.equal(stackReject({ title, descriptionText: '' }), '', `${title} must not be stack-rejected`);

  const lang = (d) => languageReject({ descriptionText: d });
  assert.equal(lang('Gute Deutschkenntnisse in Wort und Schrift.'), 'Deutschkenntnisse');
  assert.equal(lang('Sehr gute Deutschkenntnisse.'), 'Sehr gute Deutschkenntnisse');
  assert.equal(lang('Du sprichst verhandlungssicher Deutsch und Englisch'), 'verhandlungssicher');
  assert.equal(lang('- Vloeiend Nederlands en Engels'), 'Nederlands');
  assert.equal(lang('Du talar flytande svenska och engelska.'), 'svenska');
  assert.equal(lang('React, TypeScript. Fluent German is required.'), 'Fluent German');
  assert.equal(lang('Deutschkenntnisse sind von Vorteil.'), '', 'optional carve-out (DE)');
  assert.equal(lang('Fluent German is a plus.'), '', 'optional carve-out (EN)');
  assert.equal(lang('Kennis van het Nederlands is een pré.'), '', 'optional carve-out (NL)');
  assert.equal(lang('Svenska är meriterande.'), '', 'optional carve-out (SV)');
  assert.equal(lang('English only. Fluent German is a plus. We ship React daily.'), '');
  assert.equal(lang('We are a Nederlandse company; working language English.'), '', 'Nederlandse is not Nederlands');
  assert.equal(lang('Some German is a plus. Deutsch auf muttersprachlichem Niveau.'), 'muttersprachlichem',
    'carve-out is per sentence, not per description');
  // text-language rule
  const de = 'Wir suchen dich für unser Team in Berlin und bieten dir eine Rolle mit viel Verantwortung. Du arbeitest mit uns an der Plattform, die wir auch für Kunden bauen, und bist nicht allein. ';
  assert.equal(lang(de.repeat(3)), 'written in German');
  assert.equal(lang('Wij zoeken een ervaren developer voor ons team. Jij bent de spil van het platform en werkt met onze klanten, niet alleen aan code maar ook aan het product. '.repeat(3)), 'written in Dutch');
  assert.equal(lang('Szukamy osoby, która jest gotowa na nowe wyzwania oraz będzie rozwijać nasz produkt. To praca dla osoby, która nie boi się zmian, jako lider zespołu. '.repeat(3)), 'written in Polish');
  assert.equal(lang('Hledáme vývojáře, který je nadšený pro frontend a jsou pro něj důležité detaily. Naše firma nabízí práci, která je také zábava, nebo jako výzva při růstu. '.repeat(3)), 'written in Czech');
  const en = 'We are looking for a frontend engineer to join our team and you will work with React and TypeScript on the product that our customers love. ';
  assert.equal(lang(en.repeat(4) + 'Wir bieten dir ein Deutschlandticket und einen Deutschkurs.'), '', 'English ad with a German benefit line passes');
  assert.equal(lang('Du talar flytande engelska och har erfarenhet av React. Vi erbjuder en roll där du får ta stort ansvar för den tekniska plattformen. '.repeat(3)), '',
    'a Swedish-written ad must not score as German or Dutch');
  // Polish / Czech phrases, requirements context
  assert.equal(lang('**Wymagania**\n* Bardzo dobra znajomość języka polskiego'), 'znajomość języka polskiego');
  assert.equal(lang('Biegła znajomość polskiego i angielskiego (min. B2).'), 'Biegła znajomość polskiego');
  assert.equal(lang('**Požadujeme**\n* Český jazyk na úrovni rodilého mluvčího'), 'Český jazyk');
  assert.equal(lang('Požadujeme dobrou znalost češtiny.'), 'znalost češtiny');
  assert.equal(lang('**Oferujemy**\n* Kurs: język polski dla obcokrajowców'), '', 'a benefit line is not a requirement');
  assert.equal(lang('**Was wir Dir bieten**\n* Deutschkurs und Deutschlandticket\n* Muttersprachler im Team helfen dir'), '',
    'benefit section: not a requirements context');
  assert.equal(lang('**Nice to have**\n* Sehr gute Deutschkenntnisse'), '', 'nice-to-have section is the carve-out');
  assert.equal(lang('**Dein Profil**\n* Deutsch auf muttersprachlichem Niveau'), 'muttersprachlichem');

  assert.match(flagsFor({ title: 'Angular Developer', descriptionText: 'TypeScript, RxJS' }), /Angular-led.*mild negative/);
  assert.match(flagsFor({ title: 'Frontend Developer', descriptionText: 'Vue 3 and Nuxt' }), /Vue-led/);
  assert.match(flagsFor({ title: 'Vue.JS Developer', descriptionText: '' }), /^Vue-led/, 'canonical name');
  // No description: kept on a frontend title (flagged), dropped otherwise.
  assert.ok(passesFilter({ title: 'Senior Frontend Engineer', descriptionText: '' }), 'title-only frontend job kept');
  assert.ok(passesFilter({ title: 'JavaScript Developer', descriptionText: '' }), 'generic frontend title kept');
  assert.ok(!passesFilter({ title: 'Data Analyst', descriptionText: '' }), 'non-frontend title dropped');
  assert.ok(!passesFilter({ title: 'Java Developer (React nice to have)', descriptionText: '' }), 'backend title dropped');
  assert.match(flagsFor({ title: 'Frontend Developer', descriptionText: '' }), /no description/);
  assert.ok(passesFilter({ title: 'JavaScript Developer', descriptionText: 'Modern JavaScript and React' }),
    'javascript is not java');
  assert.ok(!passesFilter({ title: 'Java Developer', descriptionText: 'Java, Spring and some React' }), 'java still is');
  assert.doesNotMatch(flagsFor({ title: 'Frontend Developer', descriptionText: 'React' }), /no description/);
  assert.match(flagsFor({ title: 'sveltekit engineer', descriptionText: '' }), /^Svelte-led/, 'canonical name');
  assert.equal(flagsFor({ title: 'Frontend Developer', descriptionText: 'React; some legacy Angular' }), '',
    'React-led job with a passing Angular mention is not flagged');
  assert.equal(stackReject({ title: 'Frontend Developer', descriptionText: 'sapient tooling' }), '', 'word boundary: sap != sapient');
  console.log('self-check ok');
}

async function main() {
  if (process.argv[2] === '--self-check') return selfCheck();
  // SOURCE_LABEL only names the CSV/caption, so pipelines feeding the same
  // chat are distinguishable.
  const source = process.env.SOURCE_LABEL || 'JobSpy';
  console.log(`Starting ${source} scraper pipeline...`);

  const telegramBotToken = checkEnv('TELEGRAM_BOT_TOKEN');
  const telegramChatId = checkEnv('TELEGRAM_CHAT_ID');

  try {
    const items = loadJobs();

    if (items.length === 0) {
      console.log("No jobs found.");
      await sendTelegramMessage(telegramBotToken, telegramChatId,
        `⚠️ ${source} Scraper ran, but no jobs were found.`);
      return;
    }

    const totalScraped = items.length;
    const deduped = dedupeById(items);
    const dupsRemoved = totalScraped - deduped.length;
    console.log(`Removed ${dupsRemoved} duplicate(s) by id (${totalScraped} → ${deduped.length}).`);

    const collapsed = dedupeByTitleCompany(deduped);
    console.log(`Collapsed ${deduped.length - collapsed.length} multi-city listing(s) (${deduped.length} → ${collapsed.length}).`);

    const rejectReason = (j) => {
      const stack = stackReject(j);
      if (stack) return `stack [${stack}]`;
      const lang = languageReject(j);
      return lang ? `lang [${lang}]` : '';
    };
    const rejected = collapsed.map((j) => [j, rejectReason(j)]).filter(([, why]) => why);
    for (const [j, why] of rejected) console.log(`REJECT ${why} ${j.title} @ ${j.companyName} ${j.link || ''}`);
    const kept = collapsed.filter((j) => !rejectReason(j));

    const filtered = kept.filter(passesFilter);
    console.log(`Filtering: ${kept.length} → ${filtered.length}.`);

    const summary = `✅ Scrape complete: ${totalScraped} scraped → ${collapsed.length} after dedup → ${rejected.length} stack/language-rejected (see run log) → ${filtered.length} after filtering.`;

    if (filtered.length === 0) {
      await sendTelegramMessage(telegramBotToken, telegramChatId,
        `⚠️ ${summary} No jobs matched the filters — no CSV attached.`);
      console.log("No jobs after filtering. Summary sent. Done.");
      return;
    }

    await sendTelegramMessage(telegramBotToken, telegramChatId, `${summary} CSV attached.`);

    const flagged = filtered.map((j) => ({ ...j, flags: flagsFor(j) }));
    const csvBuffer = Buffer.from(toCsv(flagged), 'utf-8');
    const today = new Date().toISOString().slice(0, 10);
    await sendTelegramDocument(telegramBotToken, telegramChatId, csvBuffer,
      `${source.toLowerCase()}-jobs-${today}.csv`,
      `${source} scrape: ${filtered.length} jobs`);

    console.log("CSV sent to Telegram. Done.");
  } catch (error) {
    console.error("Pipeline failed:", error);
    process.exit(1);
  }
}

main();
