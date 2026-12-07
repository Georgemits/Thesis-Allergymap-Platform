/**
 * lang/el-report.js — the Greek of the Report symptoms page (report.html,
 * js/report.js). English on the left, Greek on the right; see js/lang/el.js
 * for how the Greek is written and js/i18n.js for how it is used.
 *
 * The questions are those of the VAS tool of the Allergymap papers
 * (Kalogiros et al. 2018, Fig. 2), which are in English. The ends of the
 * sliders, "Low" and "High" there, are said in Greek as the question needs:
 * symptoms run from mild to strong ("Ήπια", "Έντονα"), and how much they
 * affect work from a little to a lot ("Λίγο", "Πολύ").
 */

// ── The page as it is written (report.html) ─────────────────────────────────
I18n.add("el", {
  "AllergyMap — Report Symptoms": "AllergyMap — Αναφορά συμπτωμάτων",
  "Report Your Symptoms": "Αναφέρετε τα συμπτώματά σας",
  "Say how you feel right now, where you are. Every slider runs from 0 (no symptoms) to 12 (a severe allergic outbreak).": "Πείτε πώς νιώθετε αυτή τη στιγμή, εκεί που βρίσκεστε. Κάθε μπάρα πηγαίνει από το 0 (κανένα σύμπτωμα) έως το 12 (σοβαρή αλλεργική κρίση).",
  "Sign in to report symptoms": "Συνδεθείτε για να αναφέρετε συμπτώματα",
  "Reports are linked to your account, so your own history and personal risk estimates can be built from them. Nobody else can see who sent a report.": "Οι αναφορές συνδέονται με τον λογαριασμό σας, ώστε από αυτές να φτιάχνονται το δικό σας ιστορικό και οι προσωπικές σας εκτιμήσεις κινδύνου. Κανείς άλλος δεν μπορεί να δει ποιος έστειλε μια αναφορά.",
  "Create an account": "Δημιουργία λογαριασμού",
  "Where you are": "Πού βρίσκεστε",
  "Detecting your location…": "Εντοπίζεται η θέση σας…",
  "Map with a pin at the position of your report. Click the map or drag the pin to move it.": "Χάρτης με πινέζα στη θέση της αναφοράς σας. Κάντε κλικ στον χάρτη ή σύρετε την πινέζα για να τη μετακινήσετε.",
  "Use my location": "Χρήση της θέσης μου",
  "Is the pin where you are? If not, drag it or click the map. The exact position is stored with your report; the public map never shows single reports, only areas of about 450 m and larger.": "Είναι η πινέζα εκεί που βρίσκεστε; Αν όχι, σύρετέ την ή κάντε κλικ στον χάρτη. Η ακριβής θέση αποθηκεύεται μαζί με την αναφορά σας. Ο δημόσιος χάρτης δεν δείχνει ποτέ μεμονωμένες αναφορές, μόνο περιοχές περίπου 450 μ. και μεγαλύτερες.",
  "City": "Πόλη",
  "Choose your city…": "Επιλέξτε την πόλη σας…",
  "The map could not be shown here, so pick the city nearest to you instead.": "Ο χάρτης δεν μπόρεσε να εμφανιστεί εδώ, γι' αυτό επιλέξτε την πόλη που είναι πιο κοντά σας.",
  "Your day (VAS 0–12)": "Η ημέρα σας (VAS 0–12)",
  "Symptoms today?": "Συμπτώματα σήμερα;",
  "Rhinitis symptoms today?": "Συμπτώματα ρινίτιδας σήμερα;",
  "Asthma symptoms today?": "Συμπτώματα άσθματος σήμερα;",
  "Conjunctivitis (eyes) symptoms today?": "Συμπτώματα επιπεφυκίτιδας (μάτια) σήμερα;",
  "Low|symptoms": "Ήπια",
  "High|symptoms": "Έντονα",
  "Work/School today?": "Δουλειά/Σχολείο σήμερα;",
  "Yes": "Ναι",
  "No": "Όχι",
  "Allergy symptoms affect your work today?": "Επηρεάζουν τα συμπτώματα αλλεργίας τη δουλειά σας σήμερα;",
  "Low|impact": "Λίγο",
  "High|impact": "Πολύ",
  "Symptoms in detail (0–12)": "Τα συμπτώματα αναλυτικά (0–12)",
  "Optional. The same day, symptom by symptom.": "Προαιρετικό. Η ίδια ημέρα, σύμπτωμα προς σύμπτωμα.",
  "Sneezing": "Φτάρνισμα",
  "Runny Nose": "Καταρροή",
  "Itchy Eyes": "Φαγούρα στα μάτια",
  "Cough": "Βήχας",
  "Skin Rash": "Εξάνθημα",
  "Wheezing": "Συριγμός",
  "None": "Καθόλου",
  "Severe": "Σοβαρό",
  "Notes (optional, private)": "Σημειώσεις (προαιρετικές, ιδιωτικές)",
  "Any additional context…": "Ό,τι άλλο θέλετε να προσθέσετε…",
  "Submit Report": "Υποβολή αναφοράς"
});

// ── What the page says as it is used (js/report.js) ─────────────────────────
I18n.add("el", {
  "{value} of {max}": "{value} από {max}",
  "Position: {position}": "Θέση: {position}",
  "Your location is asked for once you are signed in.": "Η θέση σας ζητείται αφού συνδεθείτε.",
  "Your report will be placed at the pin you set.": "Η αναφορά σας θα μπει στην πινέζα που ορίσατε.",
  "Location detected. Check the pin below: drag it or click the map if it is not where you are.": "Η θέση σας εντοπίστηκε. Ελέγξτε την πινέζα παρακάτω: σύρετέ την ή κάντε κλικ στον χάρτη, αν δεν είναι εκεί που βρίσκεστε.",
  "Location detected. Your report will be placed at your position.": "Η θέση σας εντοπίστηκε. Η αναφορά σας θα μπει στη θέση σας.",
  "Detecting your location… If your browser asks, allow it, or click the map to place the pin yourself.": "Εντοπίζεται η θέση σας… Αν σας ρωτήσει ο browser, επιτρέψτε το, ή κάντε κλικ στον χάρτη για να βάλετε εσείς την πινέζα.",
  "{reason} Click the map to put the pin where you are; zoom in for an exact position.": "{reason} Κάντε κλικ στον χάρτη για να βάλετε την πινέζα εκεί που βρίσκεστε. Κάντε ζουμ για ακριβή θέση.",
  "{reason} Loading the map…": "{reason} Φορτώνει ο χάρτης…",
  "{reason} The list of cities could not be loaded either. Reload the page to try again.": "{reason} Ούτε η λίστα με τις πόλεις μπόρεσε να φορτωθεί. Φορτώστε ξανά τη σελίδα για να δοκιμάσετε πάλι.",
  "{reason} Choose the city you are in below.": "{reason} Επιλέξτε παρακάτω την πόλη όπου βρίσκεστε.",
  "This browser cannot share a location.": "Αυτός ο browser δεν μπορεί να δώσει τη θέση σας.",
  "Location access is turned off for this site.": "Η πρόσβαση στη θέση είναι κλειστή για αυτή την ιστοσελίδα.",
  "Your location could not be detected.": "Η θέση σας δεν μπόρεσε να εντοπιστεί.",
  "Choose your city above, so that the report can be placed.": "Επιλέξτε την πόλη σας παραπάνω, για να μπορεί να τοποθετηθεί η αναφορά.",
  "Your location has not arrived yet. Allow it in your browser, or click the map above to place the pin.": "Η θέση σας δεν έχει έρθει ακόμη. Επιτρέψτε την στον browser σας ή κάντε κλικ στον χάρτη παραπάνω για να βάλετε την πινέζα.",
  "Click the map above to put the pin where you are.": "Κάντε κλικ στον χάρτη παραπάνω για να βάλετε την πινέζα εκεί που βρίσκεστε.",
  "Report submitted. Thank you! It is on the map under “Symptom reports”.": "Η αναφορά υποβλήθηκε. Ευχαριστούμε! Βρίσκεται στον χάρτη, στις αναφορές συμπτωμάτων («Symptom reports»).",
  "Your session has ended. Please sign in again; nothing was sent.": "Η σύνδεσή σας έληξε. Συνδεθείτε ξανά. Δεν στάλθηκε τίποτα.",
  "Error: {message}": "Σφάλμα: {message}"
});
