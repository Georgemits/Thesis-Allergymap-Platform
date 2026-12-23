/**
 * lang/el-news.js — the Greek of the News page (news.html, js/news.js).
 * English on the left, Greek on the right; see js/lang/el.js for how the
 * Greek is written and js/i18n.js for how it is used.
 *
 * - A "post" on Bluesky or X is "δημοσίευση". The names of the organisations
 *   and of their accounts stay as they are.
 * - The posts themselves are not translated: they are shown in the language
 *   their authors wrote them in.
 */

// ── The page as it is written ───────────────────────────────────────────────
I18n.add("el", {
  "AllergyMap — News": "AllergyMap — Νέα",
  "What two organisations post on Bluesky about the air, the climate and allergy research. The posts are theirs: AllergyMap does not write, choose or check them.": "Τι δημοσιεύουν στο Bluesky δύο οργανισμοί για τον αέρα, το κλίμα και την έρευνα στις αλλεργίες. Οι δημοσιεύσεις είναι δικές τους: το AllergyMap δεν τις γράφει, δεν τις επιλέγει και δεν τις ελέγχει.",
  "Who posts here": "Ποιοι δημοσιεύουν εδώ",
  "What it is": "Τι είναι",
  "Show older posts": "Εμφάνιση παλαιότερων δημοσιεύσεων",
  "The Copernicus Atmosphere Monitoring Service and the Copernicus Climate Change Service of the European Union: pollen, Saharan dust, air quality and climate. The pollen, dust and particle estimates of AllergyMap come from the model of the first. Posts in English.": "Η Υπηρεσία Παρακολούθησης της Ατμόσφαιρας και η Υπηρεσία Κλιματικής Αλλαγής του Copernicus, της Ευρωπαϊκής Ένωσης: γύρη, σκόνη Σαχάρας, ποιότητα αέρα και κλίμα. Οι εκτιμήσεις του AllergyMap για γύρη, σκόνη και σωματίδια προέρχονται από το μοντέλο της πρώτης. Δημοσιεύσεις στα αγγλικά.",
  "Open Copernicus ECMWF on Bluesky": "Άνοιγμα του Copernicus ECMWF στο Bluesky",
  "Allergy, the scientific journal of the European Academy of Allergy and Clinical Immunology: new research on allergy, asthma and immunology. Written for researchers and doctors, not as advice for patients. Posts in English.": "Το Allergy, το επιστημονικό περιοδικό της Ευρωπαϊκής Ακαδημίας Αλλεργιολογίας και Κλινικής Ανοσολογίας (EAACI): νέα έρευνα για τις αλλεργίες, το άσθμα και την ανοσολογία. Γράφεται για ερευνητές και γιατρούς, όχι ως συμβουλή προς ασθενείς. Δημοσιεύσεις στα αγγλικά.",
  "Open Allergy EAACI on Bluesky": "Άνοιγμα του Allergy EAACI στο Bluesky",
  "Loading the posts…": "Φορτώνουν οι δημοσιεύσεις…",
  "The weather service of the National Observatory of Athens: forecasts, warnings and the transport of African dust over Greece, in Greek. The measuring stations on the map of AllergyMap are its stations. It posts on X, which does not reliably let other sites show its posts, so they are one link away.": "Η μετεωρολογική υπηρεσία του Εθνικού Αστεροσκοπείου Αθηνών: προγνώσεις, προειδοποιήσεις και μεταφορά αφρικανικής σκόνης πάνω από την Ελλάδα, στα ελληνικά. Οι σταθμοί μέτρησης στον χάρτη του AllergyMap είναι δικοί της. Δημοσιεύει στο X, που δεν αφήνει με αξιόπιστο τρόπο άλλα site να δείχνουν τις δημοσιεύσεις του, γι' αυτό εδώ υπάρχει μόνο ο σύνδεσμος.",
  "Open @meteogr on X": "Άνοιγμα του @meteogr στο X",
  "Your browser asks Bluesky's public service for the posts when this page opens, and loads their pictures from Bluesky's servers. No sign-in is needed, and AllergyMap sends Bluesky nothing about you.": "Ο browser σας ζητά τις δημοσιεύσεις από τη δημόσια υπηρεσία του Bluesky όταν ανοίγει αυτή η σελίδα, και φορτώνει τις εικόνες τους από τους διακομιστές του Bluesky. Δεν χρειάζεται σύνδεση, και το AllergyMap δεν στέλνει στο Bluesky τίποτα για εσάς."
});

// ── What js/news.js writes ──────────────────────────────────────────────────
I18n.add("el", {
  "Try again": "Δοκιμή ξανά",
  "Show the whole text": "Εμφάνιση όλου του κειμένου",
  "There are no older posts.": "Δεν υπάρχουν παλαιότερες δημοσιεύσεις.",
  "The accounts have no posts of their own to show.": "Οι λογαριασμοί δεν έχουν δικές τους δημοσιεύσεις για εμφάνιση.",
  "The posts could not be loaded from Bluesky. The links to the accounts open them there.": "Οι δημοσιεύσεις δεν μπόρεσαν να φορτωθούν από το Bluesky. Οι σύνδεσμοι των λογαριασμών τις ανοίγουν εκεί.",
  "Older posts could not be loaded from Bluesky.": "Οι παλαιότερες δημοσιεύσεις δεν μπόρεσαν να φορτωθούν από το Bluesky.",
  "Posts of {name} could not be loaded from Bluesky.": "Δημοσιεύσεις του {name} δεν μπόρεσαν να φορτωθούν από το Bluesky.",
  "Open the post on Bluesky": "Άνοιγμα της δημοσίευσης στο Bluesky",
  "Open the post on Bluesky, {when}": "Άνοιγμα της δημοσίευσης στο Bluesky, {when}",
  "Video: it plays in the post on Bluesky.": "Βίντεο: παίζει στη δημοσίευση στο Bluesky.",
  "{n} more picture in the post.": "{n} ακόμη εικόνα στη δημοσίευση.",
  "{n} more pictures in the post.": "{n} ακόμη εικόνες στη δημοσίευση."
});
