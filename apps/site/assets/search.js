// Ranks the docs entries the page already parsed. Browser-only: no deps, no DOM.
function rankDocs(query, entries) {
  const terms = [];
  for (const raw of String(query || "").toLowerCase().split(/\s+/)) {
    const w = raw.replace(/^[\W_]+|[\W_]+$/g, "") || raw; // keep operators like ->> || --force
    if (w) terms.push(w);
  }
  if (!terms.length || !Array.isArray(entries)) return [];

  const lower = (v) => String(v || "").toLowerCase();
  const words = (v) => lower(v).split(/[^a-z0-9_]+/).filter(Boolean); // _ binds: bf_codecs is one word
  const FIELDS = [["title", 8], ["heading", 4], ["text", 1]];

  const rank = (entry) => {
    let total = 0;
    for (const term of terms) {
      const loose = term.length > 2 || !/[a-z0-9_]/.test(term); // "f" should not hit every word
      let best = 0;
      for (const [field, weight] of FIELDS) {
        const raw = lower(entry[field]);
        let m = 0;
        for (const w of words(raw)) {
          const s = w === term ? 1 : loose && (w.startsWith(term) ? 0.85 : w.includes(term) ? 0.7 : 0);
          if (s > m) m = s;
        }
        if (!m && loose && raw.includes(term)) m = 0.5; // punctuation-only terms, infix inside a token
        if (weight * m > best) best = weight * m;
      }
      if (!best) return 0; // every term must appear somewhere: AND, not OR
      total += best;
    }
    const phrase = lower(query).trim();
    return total + (terms.length > 1 && phrase && lower(entry.title + " " + entry.heading).includes(phrase) ? 6 : 0);
  };

  return entries
    .map((entry, i) => [entry, i, rank(entry)])
    .filter(([, , s]) => s > 0)
    .sort((a, b) => b[2] - a[2] || a[1] - b[1])
    .map(([entry]) => entry);
}
