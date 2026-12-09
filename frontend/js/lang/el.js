/**
 * lang/el.js — the Greek of what every page shares: the header and its
 * banners, the names of the cities and of the factors, the map engine's own
 * buttons, and the messages of the backend.
 *
 * English text on the left, Greek on the right (see js/i18n.js). The tables
 * are plain JSON, so that the coverage test can read them
 * (backend/tests/test_frontend_i18n.py).
 *
 * How the Greek is written, on every page:
 * - the participant is addressed in the polite plural ("Συνδεθείτε");
 * - "password" is "κωδικός πρόσβασης", so that it is never taken for the
 *   6-digit code that is emailed ("κωδικός", "κωδικός επαλήθευσης"); only
 *   the "Forgot password?" link, which stands beside the password's own
 *   label, says "κωδικός" for short;
 * - a sentence that English joins with ";" becomes two sentences, because
 *   ";" is the Greek question mark;
 * - distances keep their international signs (m, km), as the map's own
 *   scale writes them;
 * - a factor's name inside a sentence stands after "για" ("εκτιμήσεις για
 *   γύρη ελιάς"), so that no name has to change its ending.
 */

// ── The header (js/navbar.js) ───────────────────────────────────────────────
I18n.add("el", {
  "Language": "Γλώσσα",
  "Research platform": "Ερευνητική πλατφόρμα",
  "University of Patras · Information only, not medical advice": "Πανεπιστήμιο Πατρών – Μόνο για ενημέρωση, όχι ιατρική συμβουλή",
  "Not medical advice": "Όχι ιατρική συμβουλή",
  "AllergyMap: the map": "AllergyMap: ο χάρτης",
  "Allergy and air monitoring Greece": "Παρακολούθηση αλλεργιών και αέρα στην Ελλάδα",
  "Menu": "Μενού",
  "Main|navigation": "Κύριο μενού",
  "Map": "Χάρτης",
  "myHealth": "myHealth",
  "News": "Νέα",
  "Report symptoms": "Αναφορά συμπτωμάτων",
  "Sign in": "Σύνδεση",
  "Sign out": "Αποσύνδεση"
});

// ── The banners under the header (js/navbar.js) ─────────────────────────────
I18n.add("el", {
  "<strong>Demo account.</strong> The symptom reports of this account are <strong>simulated</strong>, to show how the forecast learns; the pollen, dust and weather data are real.": "<strong>Δοκιμαστικός λογαριασμός.</strong> Οι αναφορές συμπτωμάτων αυτού του λογαριασμού είναι <strong>προσομοιωμένες</strong>, για να φαίνεται πώς μαθαίνει η πρόγνωση. Τα δεδομένα για τη γύρη, τη σκόνη και τον καιρό είναι πραγματικά.",
  "Low allergy risk on {day}": "{day}: χαμηλός κίνδυνος αλλεργίας",
  "Moderate allergy risk on {day}": "{day}: μέτριος κίνδυνος αλλεργίας",
  "High allergy risk on {day}": "{day}: υψηλός κίνδυνος αλλεργίας",
  "Very high allergy risk on {day}": "{day}: πολύ υψηλός κίνδυνος αλλεργίας",
  "Allergy risk on {day}": "{day}: κίνδυνος αλλεργίας",
  ", mainly from {cause}.": ", κυρίως από {cause}.",
  "See your forecast": "Δείτε την πρόγνωσή σας",
  "Dismiss this alert": "Κλείσιμο της ειδοποίησης"
});

// ── The cities data is collected for (backend/app/utils/geo.py): the name, and "in" the city ──
I18n.add("el", {
  "Athens": "Αθήνα",
  "Thessaloniki": "Θεσσαλονίκη",
  "Patras": "Πάτρα",
  "Heraklion": "Ηράκλειο",
  "Ioannina": "Ιωάννινα",
  "Larissa": "Λάρισα",
  "Volos": "Βόλος",
  "Rhodes": "Ρόδος",
  "Chania": "Χανιά",
  "Alexandroupoli": "Αλεξανδρούπολη",
  "in Athens": "στην Αθήνα",
  "in Thessaloniki": "στη Θεσσαλονίκη",
  "in Patras": "στην Πάτρα",
  "in Heraklion": "στο Ηράκλειο",
  "in Ioannina": "στα Ιωάννινα",
  "in Larissa": "στη Λάρισα",
  "in Volos": "στον Βόλο",
  "in Rhodes": "στη Ρόδο",
  "in Chania": "στα Χανιά",
  "in Alexandroupoli": "στην Αλεξανδρούπολη"
});

// ── The factors a participant can declare (backend/app/models/allergy_profile.py) ──
I18n.add("el", {
  "Olive pollen": "Γύρη ελιάς",
  "Grass pollen": "Γύρη αγρωστωδών",
  "Birch pollen": "Γύρη σημύδας",
  "Alder pollen": "Γύρη σκλήθρου",
  "Ragweed pollen (ambrosia)": "Γύρη αμβροσίας",
  "Mugwort pollen (artemisia)": "Γύρη αρτεμισίας",
  "Saharan dust": "Σκόνη Σαχάρας",
  "Airborne particulates (PM10 / PM2.5)": "Αιωρούμενα σωματίδια (PM10 / PM2.5)"
});

// ── The levels of an allergen or of particles, as the scales name them (js/scales.js) ──
I18n.add("el", {
  "None|level": "Μηδενικό",
  "Low|level": "Χαμηλό",
  "Moderate|level": "Μέτριο",
  "High|level": "Υψηλό",
  "Very high|level": "Πολύ υψηλό"
});

// ── What the backend names in English and the pages show: variables, units, questions ──
// (app/services/grid_frames.py VARIABLES, app/services/crowd_map.py MEASURE_LABELS)
I18n.add("el", {
  "Air temperature": "Θερμοκρασία αέρα",
  "Relative humidity": "Σχετική υγρασία",
  "Particulates PM10": "Σωματίδια PM10",
  "Fine particulates PM2.5": "Λεπτά σωματίδια PM2.5",
  "grains/m³": "κόκκοι/m³",
  "All symptoms": "Όλα τα συμπτώματα",
  "Rhinitis": "Ρινίτιδα",
  "Asthma": "Άσθμα",
  "Conjunctivitis (eyes)": "Επιπεφυκίτιδα (μάτια)"
});

// ── The bands of the personal risk score (js/navbar.js riskBandName): "κίνδυνος" is masculine ──
I18n.add("el", {
  "Low|risk": "Χαμηλός",
  "Moderate|risk": "Μέτριος",
  "High|risk": "Υψηλός",
  "Very high|risk": "Πολύ υψηλός"
});

// ── Words and phrases that more than one page says ──────────────────────────
I18n.add("el", {
  " of {max}, mean score ": " από {max}, μέσο σκορ ",
  "30 days": "30 ημέρες",
  "7 days": "7 ημέρες",
  "Account": "Λογαριασμός",
  "Choose your city…": "Επιλέξτε την πόλη σας…",
  "City": "Πόλη",
  "Colour of the mean score, from green at 0 through yellow and orange to red at 12": "Χρώμα του μέσου σκορ, από πράσινο στο 0, μέσω κίτρινου και πορτοκαλί, έως κόκκινο στο 12",
  "Cough": "Βήχας",
  "Create an account": "Δημιουργία λογαριασμού",
  "Dates": "Ημερομηνίες",
  "Dust and particles": "Σκόνη και σωματίδια",
  "Effect on work": "Επίδραση στη δουλειά",
  "Environment": "Περιβάλλον",
  "E|compass": "Α",
  "Factor": "Παράγοντας",
  "From": "Από",
  "High": "Υψηλό",
  "Highest": "Υψηλότερο",
  "Humidity": "Υγρασία",
  "Level": "Επίπεδο",
  "Loading…": "Φορτώνει…",
  "Low": "Χαμηλό",
  "Mean": "Μέσος",
  "Mean score": "Μέσο σκορ",
  "New password": "Νέος κωδικός πρόσβασης",
  "No data": "Χωρίς δεδομένα",
  "N|compass": "Β",
  "Period": "Περίοδος",
  "Repeat new password": "Επανάληψη του νέου κωδικού πρόσβασης",
  "Reports": "Αναφορές",
  "Reports in an area": "Αναφορές σε μια περιοχή",
  "Sneezing": "Φτάρνισμα",
  "S|compass": "Ν",
  "Temperature": "Θερμοκρασία",
  "To": "Έως",
  "Wheezing": "Συριγμός",
  "W|compass": "Δ",
  "no data": "χωρίς δεδομένα",
  "on {day}": "στις {day}",
  "{from} to {to}": "{from} έως {to}",
  "{low} to under {high}": "{low} έως κάτω από {high}",
  "{low} to {high}": "{low} έως {high}",
  "{measure} · area of about {size}": "{measure} · περιοχή περίπου {size}",
  "{n} report": "{n} αναφορά",
  "{n} reports": "{n} αναφορές"
});

// ── The map engine's own texts (MapLibre's `locale` option; see I18n.mapLocale) ──
I18n.add("el", {
  "MapLibre:AttributionControl.ToggleAttribution": "Εμφάνιση ή απόκρυψη των πηγών του χάρτη",
  "MapLibre:CooperativeGesturesHandler.WindowsHelpText": "Πατήστε Ctrl και κυλήστε για ζουμ στον χάρτη",
  "MapLibre:CooperativeGesturesHandler.MacHelpText": "Πατήστε ⌘ και κυλήστε για ζουμ στον χάρτη",
  "MapLibre:CooperativeGesturesHandler.MobileHelpText": "Χρησιμοποιήστε δύο δάχτυλα για να μετακινήσετε τον χάρτη",
  "MapLibre:Map.Title": "Χάρτης",
  "MapLibre:Marker.Title": "Πινέζα στον χάρτη",
  "MapLibre:NavigationControl.ResetBearing": "Επαναφορά του χάρτη προς τον βορρά",
  "MapLibre:NavigationControl.ZoomIn": "Μεγέθυνση",
  "MapLibre:NavigationControl.ZoomOut": "Σμίκρυνση",
  "MapLibre:Popup.Close": "Κλείσιμο"
});

// ── Messages that arrive as English sentences and are shown inside a page (I18n.message) ──
// From js/api.js when the backend cannot be reached or answers without a
// message, and from the backend about accounts (app/routes/auth.py,
// app/models/user.py, app/utils/auth.py, app/__init__.py).
I18n.addMessages("el", {
  "Could not reach the server. Check your connection and try again.": "Δεν ήταν δυνατή η επικοινωνία με τον διακομιστή. Ελέγξτε τη σύνδεσή σας και δοκιμάστε ξανά.",
  "Request failed (HTTP {status}).": "Το αίτημα απέτυχε (HTTP {status}).",
  "Wrong email or password.": "Λάθος email ή κωδικός πρόσβασης.",
  "That code is not right, or it has expired. Check the most recent email, or ask for a new code.": "Ο κωδικός δεν είναι σωστός ή έχει λήξει. Δείτε το πιο πρόσφατο email ή ζητήστε νέο κωδικό.",
  "Email sending is not set up on this server yet, so accounts cannot be created right now.": "Η αποστολή email δεν έχει ρυθμιστεί ακόμη σε αυτόν τον διακομιστή, οπότε προς το παρόν δεν μπορούν να δημιουργηθούν λογαριασμοί.",
  "Too many attempts. Please try again in 1 minute.": "Πάρα πολλές προσπάθειες. Δοκιμάστε ξανά σε 1 λεπτό.",
  "Too many attempts. Please try again in {minutes} minutes.": "Πάρα πολλές προσπάθειες. Δοκιμάστε ξανά σε {minutes} λεπτά.",
  "Enter the 6-digit code from the email.": "Γράψτε τον 6ψήφιο κωδικό από το email.",
  "This email already has an account. Sign in instead.": "Υπάρχει ήδη λογαριασμός με αυτό το email. Συνδεθείτε.",
  "Choose a password different from your current one.": "Διαλέξτε κωδικό πρόσβασης διαφορετικό από τον τωρινό σας.",
  "That password is not correct.": "Ο κωδικός πρόσβασης δεν είναι σωστός.",
  "Sign in to continue.": "Συνδεθείτε για να συνεχίσετε.",
  "Cross-site request refused.": "Το αίτημα απορρίφθηκε, γιατί ήρθε από άλλη ιστοσελίδα.",
  "Email is required.": "Το email είναι υποχρεωτικό.",
  "Email must be at most {n} characters.": "Το email μπορεί να έχει έως {n} χαρακτήρες.",
  "Enter a valid email address, like name@example.com.": "Γράψτε μια έγκυρη διεύθυνση email, όπως name@example.com.",
  "The part before the @ is too long.": "Το τμήμα πριν από το @ είναι πολύ μεγάλο.",
  "Password is required.": "Ο κωδικός πρόσβασης είναι υποχρεωτικός.",
  "Password must be at least {n} characters.": "Ο κωδικός πρόσβασης πρέπει να έχει τουλάχιστον {n} χαρακτήρες.",
  "Password must be at most {n} characters.": "Ο κωδικός πρόσβασης μπορεί να έχει έως {n} χαρακτήρες."
});
