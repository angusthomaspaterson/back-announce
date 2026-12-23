// Best of the year: a feature page gathering the year-end lists, shows and mixes from across
// the catalogue (Angus, 22 Dec 2026). The gatherer decides what belongs and keeps it after it
// leaves its show's latest 25 (is_best_of and write_best in gatherer/gather.py); the bundle
// lists it as "best". Next year: change BEST here and BEST_YEAR and its dates there.

export const BEST = {
  year: 2026,
  showFrom: '2026-12-01T00:00:00Z',    // the feed's banner and chip appear from here...
  showUntil: '2027-02-01T00:00:00Z',   // ...until here; the page itself stays at #best
  // The feature image for the tile and the page's top band, with the title lettered on it: a
  // 16:9 one for phones and a 3:1 one for wide screens. null: a mosaic of the lists' own covers.
  // Photo: Barney Goodman, Unsplash (https://unsplash.com/photos/6jM11cIenb0).
  image: {phone: 'img/best-2026-phone.jpg', wide: 'img/best-2026-laptop.jpg'},
};

/** The feed's banner and chip show through December and January. */
export function bestSeason(now = new Date().toISOString()) { return now >= BEST.showFrom && now < BEST.showUntil; }

/** The page's three sections, by the source's main category. */
export const SECTIONS = [
  ['writing', 'Lists and writing'],
  ['radio', 'Radio and mixes'],
  ['podcasts', 'Podcasts'],
];
export const sectionOf = group => group === 'Writing' ? 'writing' : group === 'Podcasts' ? 'podcasts' : 'radio';
