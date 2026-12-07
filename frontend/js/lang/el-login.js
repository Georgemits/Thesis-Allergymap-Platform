/**
 * lang/el-login.js — the Greek of the Sign in page (login.html, js/auth.js).
 * English on the left, Greek on the right; see js/lang/el.js for how the
 * Greek is written and js/i18n.js for how it is used.
 */

// ── The page as it is written (login.html) ──────────────────────────────────
I18n.add("el", {
  "AllergyMap — Sign in": "AllergyMap — Σύνδεση",
  "Welcome back. Sign in to report symptoms and keep your allergy profile.": "Καλώς ήρθατε ξανά. Συνδεθείτε για να αναφέρετε συμπτώματα και να κρατάτε το προφίλ αλλεργίας σας.",
  "Account": "Λογαριασμός",
  "Create account": "Δημιουργία λογαριασμού",
  "Create account|tab": "Εγγραφή",
  "Email": "Email",
  "Password": "Κωδικός πρόσβασης",
  "Forgot password?": "Ξεχάσατε τον κωδικό;",
  "Show": "Εμφάνιση",
  "Hide": "Απόκρυψη",
  "Show password": "Εμφάνιση του κωδικού πρόσβασης",
  "Hide password": "Απόκρυψη του κωδικού πρόσβασης",
  "@new-here": "Πρώτη φορά στο AllergyMap; <a href=\"#register\" class=\"text-link\" data-go=\"register\">Δημιουργήστε λογαριασμό</a>",
  "At least 8 characters. A short phrase is easier to remember than a complicated word.": "Τουλάχιστον 8 χαρακτήρες. Μια σύντομη φράση τη θυμάστε πιο εύκολα από μια περίπλοκη λέξη.",
  "Repeat password": "Επανάληψη του κωδικού πρόσβασης",
  "We email you a 6-digit code to confirm the address. Your email is used only to sign you in and to reset your password. It is never shown with your symptom reports.": "Σας στέλνουμε με email έναν 6ψήφιο κωδικό, για να επιβεβαιώσετε τη διεύθυνση. Το email σας χρησιμοποιείται μόνο για τη σύνδεσή σας και για την αλλαγή του κωδικού πρόσβασης. Δεν εμφανίζεται ποτέ μαζί με τις αναφορές συμπτωμάτων σας.",
  "@code-sent-new": "Αν το <strong id=\"verifyEmailShown\"></strong> μπορεί να χρησιμοποιηθεί για νέο λογαριασμό, του στείλαμε έναν 6ψήφιο κωδικό. Ο κωδικός λήγει σε 10 λεπτά.",
  "@already-registered": "Έχετε ήδη λογαριασμό με αυτό το email; Τότε σας στείλαμε μια υπενθύμιση: <a href=\"#signin\" class=\"text-link\" data-go=\"signin\">συνδεθείτε</a>.",
  "Verification code": "Κωδικός επαλήθευσης",
  "Verify and create account": "Επαλήθευση και δημιουργία λογαριασμού",
  "Resend code": "Αποστολή νέου κωδικού",
  "Use a different email": "Χρήση άλλου email",
  "Send reset code": "Αποστολή κωδικού επαναφοράς",
  "Back to sign in": "Πίσω στη σύνδεση",
  "@code-sent-reset": "Αν το <strong id=\"resetEmailShown\"></strong> έχει λογαριασμό στο AllergyMap, του στείλαμε έναν 6ψήφιο κωδικό. Ο κωδικός λήγει σε 10 λεπτά.",
  "Reset code": "Κωδικός επαναφοράς",
  "New password": "Νέος κωδικός πρόσβασης",
  "At least 8 characters. You will be signed out everywhere else.": "Τουλάχιστον 8 χαρακτήρες. Θα αποσυνδεθείτε από κάθε άλλη συσκευή.",
  "Repeat new password": "Επανάληψη του νέου κωδικού πρόσβασης",
  "Set new password": "Ορισμός νέου κωδικού πρόσβασης",
  "@signed-in-as": "Έχετε συνδεθεί ως <strong id=\"signedInEmail\" class=\"mono\"></strong>.",
  "Continue": "Συνέχεια",
  "AllergyMap is a research platform of the University of Patras. Your reports help relate allergy symptoms to pollen, dust and weather across Greece.": "Το AllergyMap είναι ερευνητική πλατφόρμα του Πανεπιστημίου Πατρών. Οι αναφορές σας βοηθούν να συσχετιστούν τα συμπτώματα αλλεργίας με τη γύρη, τη σκόνη και τον καιρό σε όλη την Ελλάδα."
});

// ── What the page says as it is used (js/auth.js) ───────────────────────────
I18n.add("el", {
  "Create your account": "Δημιουργήστε τον λογαριασμό σας",
  "It takes a minute: your email, a password, and a code we send you.": "Χρειάζεται ένα λεπτό: το email σας, ένας κωδικός πρόσβασης και ένας κωδικός που σας στέλνουμε.",
  "Check your email": "Ελέγξτε το email σας",
  "Enter the code to finish creating your account.": "Γράψτε τον κωδικό, για να ολοκληρωθεί η δημιουργία του λογαριασμού σας.",
  "Reset your password": "Αλλαγή του κωδικού πρόσβασης",
  "Enter the email you signed up with and we will send you a code.": "Γράψτε το email με το οποίο κάνατε εγγραφή και θα σας στείλουμε έναν κωδικό.",
  "Choose a new password": "Διαλέξτε νέο κωδικό πρόσβασης",
  "Enter the code from the email and your new password.": "Γράψτε τον κωδικό από το email και τον νέο σας κωδικό πρόσβασης.",
  "You are signed in": "Έχετε συνδεθεί",
  "Carry on where you were, or sign out on this device.": "Συνεχίστε από εκεί που ήσασταν ή αποσυνδεθείτε από αυτή τη συσκευή.",
  "This copy of AllergyMap has no email service set up, so codes are not emailed: they are written to the server log (with Docker: docker compose logs backend).": "Αυτό το αντίγραφο του AllergyMap δεν έχει ρυθμισμένη υπηρεσία email, οπότε οι κωδικοί δεν στέλνονται με email: γράφονται στο αρχείο καταγραφής του διακομιστή (με Docker: docker compose logs backend).",
  "Enter your email address.": "Γράψτε τη διεύθυνση email σας.",
  "Enter a password.": "Γράψτε έναν κωδικό πρόσβασης.",
  "Use at least {n} characters.": "Χρησιμοποιήστε τουλάχιστον {n} χαρακτήρες.",
  "Use at most {n} characters.": "Χρησιμοποιήστε έως {n} χαρακτήρες.",
  "Resend code in {seconds} s": "Νέος κωδικός σε {seconds} δευτ.",
  "Too many attempts. Please wait a little and try again.": "Πάρα πολλές προσπάθειες. Περιμένετε λίγο και δοκιμάστε ξανά.",
  "Enter your password.": "Γράψτε τον κωδικό πρόσβασής σας.",
  "Signed in. Taking you back…": "Συνδεθήκατε. Σας πηγαίνουμε εκεί που ήσασταν…",
  "The two passwords do not match.": "Οι δύο κωδικοί πρόσβασης δεν είναι ίδιοι.",
  "If the address can be used, a new code is on its way. Only the newest code works.": "Αν η διεύθυνση μπορεί να χρησιμοποιηθεί, σας έρχεται νέος κωδικός. Ισχύει μόνο ο πιο πρόσφατος κωδικός.",
  "Please enter your details again, then use the code from your email.": "Γράψτε ξανά τα στοιχεία σας και μετά χρησιμοποιήστε τον κωδικό από το email σας.",
  "Your account is ready and you are signed in.": "Ο λογαριασμός σας είναι έτοιμος και έχετε συνδεθεί.",
  "If the address has an account, a new code is on its way. Only the newest code works.": "Αν η διεύθυνση έχει λογαριασμό, σας έρχεται νέος κωδικός. Ισχύει μόνο ο πιο πρόσφατος κωδικός.",
  "Password changed. You are signed in.": "Ο κωδικός πρόσβασης άλλαξε. Έχετε συνδεθεί.",
  "Please sign in or create an account to continue.": "Συνδεθείτε ή δημιουργήστε λογαριασμό για να συνεχίσετε."
});
