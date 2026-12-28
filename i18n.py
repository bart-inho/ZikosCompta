"""Textes des documents imprimés (factures, devis, bilan) en français et en allemand.
L'interface de l'app reste en français ; seuls les documents remis aux clients ou au fisc changent de langue.
Ajouter une langue : copier le bloc "de", traduire, et ajouter l'entrée dans LANGS.
"""
LANGS = {"fr": "Français", "de": "Deutsch"}

LINE_CATS = {
    "fr": {"prestation": "Prestation (revenu)", "defraiement": "Défraiement / frais refacturés",
           "droits": "Droits d'auteur / droits voisins", "cours": "Cours"},
    "de": {"prestation": "Leistung (Ertrag)", "defraiement": "Spesen / weiterverrechnete Kosten",
           "droits": "Urheber- und Leistungsschutzrechte", "cours": "Unterricht"},
}
EXPENSE_CATS = {
    "fr": {"transport": "Transports / déplacements", "carburant": "Carburant", "repas": "Repas",
           "materiel": "Matériel", "investissement": "Mobilier et matériel durable",
           "logiciel": "Logiciels / abonnements", "local": "Loyer studio / local",
           "commission": "Commissions retenues (plateformes, sociétés de gestion)", "autre": "Autres frais"},
    "de": {"transport": "Transport / Reisen", "carburant": "Treibstoff", "repas": "Verpflegung",
           "materiel": "Material", "investissement": "Mobiliar und langlebiges Material",
           "logiciel": "Software / Abonnemente", "local": "Miete Studio / Raum",
           "commission": "Einbehaltene Kommissionen (Plattformen, Verwertungsgesellschaften)", "autre": "Übrige Aufwände"},
}

# Classes d'amortissement du matériel durable (taux : app.ASSET_RATES)
ASSET_CLASSES = {
    "fr": {"live": "Matériel live et instruments (in-ears, systèmes sans fil, ampli…)",
           "informatique": "Informatique et audio numérique (ordinateur, téléphone, carte son, logiciels)",
           "mobilier": "Mobilier et aménagement (armoires, bureau, rangements, traitement acoustique)",
           "outils": "Accessoires et petit équipement (flight cases, pieds, câbles, outillage)"},
    "de": {"live": "Live-Equipment und Instrumente (In-Ears, Funksysteme, Verstärker…)",
           "informatique": "Informatik und digitales Audio (Computer, Telefon, Audio-Interface, Software)",
           "mobilier": "Mobiliar und Einrichtung (Schränke, Pult, Aufbewahrung, Raumakustik)",
           "outils": "Zubehör und Kleingeräte (Flightcases, Ständer, Kabel, Werkzeug)"},
}

ASSET_SHORT = {
    "fr": {"live": "Live / instruments", "informatique": "Informatique", "mobilier": "Mobilier", "outils": "Accessoires"},
    "de": {"live": "Live / Instrumente", "informatique": "Informatik", "mobilier": "Mobiliar", "outils": "Zubehör"},
}

# Sortie de matériel durable avant la fin de l'amortissement (sans revente)
DISPOSALS = {"fr": {"casse": "cassé", "inutilise": "plus utilisé"},
             "de": {"casse": "defekt", "inutilise": "nicht mehr verwendet"}}

# Facture / devis (doc_print.html)
DOC = {
    "fr": {
        "facture": "Facture", "devis": "Devis", "draft": "BROUILLON",
        "no_facture": "Numéro de facture", "no_devis": "Numéro de devis", "date": "Date",
        "due": "Payable jusqu'au", "valid": "Valable jusqu'au", "event": "Date de l'événement",
        "pos": "Pos", "desc": "Description", "qty": "Quantité", "unit": "Prix unitaire", "price": "Prix (CHF)",
        "total": "Total", "print": "Imprimer / Enregistrer en PDF", "share": "Partager",
        # QR-facture (textes imposés par la norme SIX)
        "receipt": "Récépissé", "payment": "Section paiement", "account": "Compte / Payable à",
        "payer": "Payable par", "currency": "Monnaie", "amount": "Montant", "depot": "Point de dépôt",
        "info": "Informations supplémentaires", "info_no": "N° de facture",
    },
    "de": {
        "facture": "Rechnung", "devis": "Offerte", "draft": "ENTWURF",
        "no_facture": "Rechnungsnummer", "no_devis": "Offertnummer", "date": "Datum",
        "due": "Zahlbar bis", "valid": "Gültig bis", "event": "Datum des Anlasses",
        "pos": "Pos", "desc": "Beschreibung", "qty": "Menge", "unit": "Einzelpreis", "price": "Preis (CHF)",
        "total": "Total", "print": "Drucken / Als PDF speichern", "share": "Teilen",
        "receipt": "Empfangsschein", "payment": "Zahlteil", "account": "Konto / Zahlbar an",
        "payer": "Zahlbar durch", "currency": "Währung", "amount": "Betrag", "depot": "Annahmestelle",
        "info": "Zusätzliche Informationen", "info_no": "Rechnungsnr.",
    },
}

# Bilan et compte de résultat (reportpdf.py, report.html)
REPORT = {
    "fr": {
        "title": "Comptabilité", "h1": "Activité indépendante – comptes", "who": "musicien·ne indépendant·e",
        "period": "Période du", "to": "au",
        "method": "comptabilité simplifiée (art. 957 al. 2 CO), principe d'encaissement",
        "mixed": "compte bancaire privé utilisé aussi pour l'activité", "separate": "compte bancaire séparé",
        "printed": "édité le",
        "s1": "1. Recettes et dépenses", "income": "Recettes encaissées", "total_income": "Total recettes",
        "costs": "Dépenses", "total_costs": "Total dépenses", "profit": "Bénéfice", "loss": "Perte",
        "of_year": "de l'exercice",
        "detail": "Détail ligne par ligne en annexe. Mobilier et matériel durable achetés en {y} ({v} CHF) : portés à l'actif, pas dans les dépenses ; seuls l'amortissement de l'année et la valeur restante du matériel sorti sont des charges (plan d'amortissement dans le bilan).",
        "s2": "2. État des actifs et des passifs au", "assets": "Actifs", "bank": "Banque (compte de l'activité)",
        "equipment": "Mobilier et matériel durable", "total_assets": "Total actifs", "liabilities": "Passifs",
        "debts": "Dettes de l'activité", "capital_end": "Capital propre au 31.12.", "total_liab": "Total passifs",
        "no_bank": "L'activité n'a pas de compte bancaire propre : les encaissements et les paiements passent par le compte privé, déclaré avec la fortune privée.",
        "bank_est": "* Solde au 31.12 non saisi dans Réglages : solde calculé, sans prélèvements privés.",
        "no_debts": "Les dépenses sont enregistrées à leur paiement : aucune facture fournisseur ouverte au 31.12.",
        "no_amort": "Matériel durable : valeur comptable après amortissement (voir le plan d'amortissement).",
        "amort": "Amortissements", "s_amort": "Plan d'amortissement",
        "amort_note": "Amortissement dégressif sur la valeur comptable aux taux de l'AFC (notice A 1995), taux annuel complet l'année d'achat. Le solde est amorti entièrement quand il passe sous 1 CHF.",
        "amort_start_note": "Matériel acheté avant {y} : amorti dès {y}, à partir du prix d'achat (pas de rattrapage des années précédentes).",
        "amort_none": "° sans classe d'amortissement : porté au prix d'achat, non amorti. À compléter dans le frais.",
        "a_bought": "Achat", "a_item": "Objet", "a_class": "Classe", "a_rate": "Taux", "a_cost": "Prix d'achat",
        "a_open": "Valeur 01.01", "a_amort": "Amort.", "a_close": "Valeur 31.12", "no_assets": "Aucun matériel durable.",
        "disposals": "Matériel sorti (valeur restante)", "a_out": "Sortie", "out_on": "sorti le {d}, {r}",
        "out_note": "Matériel sorti (cassé ou plus utilisé) : sa valeur au 01.01, ou son prix s'il est acheté dans l'année, passe entièrement en charge à la sortie ; pas d'amortissement en plus cette année-là.",
        "s3": "3. Prélèvements et apports privés", "capital_start": "Capital propre au",
        "contrib": "Apports privés", "contrib_mixed": "(dépenses et matériel payés avec l'argent privé)",
        "withdr": "Prélèvements privés", "withdr_mixed": "(recettes encaissées sur le compte privé)",
        "withdr_sep": "(montants sortis vers le privé)",
        "net_formula": "Prélèvements nets = solde au 01.01 ({a}) + recettes − dépenses − matériel − solde au 31.12 ({b}).",
        "s4": "4. Débiteurs au", "invoice": "Facture", "client": "Client", "object": "Objet",
        "open_total": "Total des factures ouvertes",
        "debt_note": "Principe d'encaissement : ces montants seront comptés en recettes l'année de leur paiement.",
        "no_open": "Aucune facture ouverte au",
        "certify": "Je certifie que les présentes indications sont complètes et conformes à la vérité.",
        "place": "Lieu et date", "sign": "Signature",
        "annex_a": "Annexe A – Relevé des recettes", "paid_on": "Encaissé le", "doc": "Pièce", "payer": "Client / payeur",
        "statement": "décompte", "gross_fee": "brut {g}, commission {f}",
        "no_income": "Aucune recette encaissée.",
        "annex_b": "Annexe B – Relevé des dépenses", "date": "Date", "no": "N°", "supplier": "Fournisseur",
        "nature": "Nature", "category": "Catégorie", "total": "Total",
        "total_b": "Total (dont mobilier et matériel durable {v})", "fee_row": "Commission retenue sur",
        "no_receipt": "° sans justificatif numérisé dans ZikosCompta. Justificatifs conservés 10 ans.",
        "no_costs": "Aucune dépense.",
        "cr_title": "Compte de résultat {y}", "bilan_title": "Bilan au 31.12.{y}",
        "see_bilan": "Actifs, passifs et prélèvements et apports privés : voir le bilan au 31.12.{y}.",
        "see_cr": "Bénéfice ou perte : voir le compte de résultat {y}.",
    },
    "de": {
        "title": "Buchhaltung", "h1": "Selbständige Erwerbstätigkeit – Abschluss", "who": "selbständige/r Musiker/in",
        "period": "Periode vom", "to": "bis",
        "method": "vereinfachte Buchführung (Art. 957 Abs. 2 OR), Ist-Prinzip (vereinnahmte Entgelte)",
        "mixed": "Privatkonto auch für die Tätigkeit verwendet", "separate": "separates Geschäftskonto",
        "printed": "erstellt am",
        "s1": "1. Einnahmen und Ausgaben", "income": "Vereinnahmte Erträge", "total_income": "Total Einnahmen",
        "costs": "Ausgaben", "total_costs": "Total Ausgaben", "profit": "Gewinn", "loss": "Verlust",
        "of_year": "des Geschäftsjahres",
        "detail": "Einzelaufstellung im Anhang. Mobiliar und langlebiges Material gekauft {y} ({v} CHF): aktiviert, nicht in den Ausgaben; nur die Abschreibung des Jahres und der Restwert von ausgeschiedenem Material sind Aufwand (Abschreibungsplan in der Bilanz).",
        "s2": "2. Aufstellung über Aktiven und Passiven per", "assets": "Aktiven", "bank": "Bank (Geschäftskonto)",
        "equipment": "Mobiliar und langlebiges Material", "total_assets": "Total Aktiven", "liabilities": "Passiven",
        "debts": "Geschäftsschulden", "capital_end": "Eigenkapital per 31.12.", "total_liab": "Total Passiven",
        "no_bank": "Die Tätigkeit hat kein eigenes Bankkonto: Einnahmen und Zahlungen laufen über das Privatkonto, das mit dem Privatvermögen deklariert wird.",
        "bank_est": "* Saldo per 31.12. nicht in den Einstellungen erfasst: berechneter Saldo, ohne Privatbezüge.",
        "no_debts": "Ausgaben werden bei Zahlung erfasst: keine offenen Lieferantenrechnungen per 31.12.",
        "no_amort": "Langlebiges Material: Buchwert nach Abschreibung (siehe Abschreibungsplan).",
        "amort": "Abschreibungen", "s_amort": "Abschreibungsplan",
        "amort_note": "Degressive Abschreibung auf dem Buchwert zu den Sätzen der ESTV (Merkblatt A 1995), voller Jahressatz im Anschaffungsjahr. Ein Restwert unter 1 CHF wird ganz abgeschrieben.",
        "amort_start_note": "Vor {y} gekauftes Material: ab {y} vom Anschaffungswert abgeschrieben (keine Nachholung früherer Jahre).",
        "amort_none": "° ohne Abschreibungsklasse: zum Anschaffungswert, nicht abgeschrieben. In der Ausgabe ergänzen.",
        "a_bought": "Kauf", "a_item": "Gegenstand", "a_class": "Klasse", "a_rate": "Satz", "a_cost": "Anschaffung",
        "a_open": "Wert 01.01.", "a_amort": "Abschr.", "a_close": "Wert 31.12.", "no_assets": "Kein langlebiges Material.",
        "disposals": "Ausgeschiedenes Material (Restwert)", "a_out": "Abgang", "out_on": "ausgeschieden am {d}, {r}",
        "out_note": "Ausgeschiedenes Material (defekt oder nicht mehr verwendet): Der Wert per 01.01., oder der Kaufpreis bei Kauf im selben Jahr, wird beim Abgang ganz als Aufwand verbucht; keine zusätzliche Abschreibung in diesem Jahr.",
        "s3": "3. Privatbezüge und Privateinlagen", "capital_start": "Eigenkapital per",
        "contrib": "Privateinlagen", "contrib_mixed": "(Ausgaben und Material mit privatem Geld bezahlt)",
        "withdr": "Privatbezüge", "withdr_mixed": "(Einnahmen auf dem Privatkonto eingegangen)",
        "withdr_sep": "(ins Privatvermögen übertragene Beträge)",
        "net_formula": "Netto-Privatbezüge = Saldo per 01.01. ({a}) + Einnahmen − Ausgaben − Material − Saldo per 31.12. ({b}).",
        "s4": "4. Debitoren per", "invoice": "Rechnung", "client": "Kunde", "object": "Gegenstand",
        "open_total": "Total offene Rechnungen",
        "debt_note": "Ist-Prinzip: Diese Beträge werden im Jahr ihrer Bezahlung als Einnahmen erfasst.",
        "no_open": "Keine offenen Rechnungen per",
        "certify": "Ich bestätige, dass diese Angaben vollständig sind und der Wahrheit entsprechen.",
        "place": "Ort und Datum", "sign": "Unterschrift",
        "annex_a": "Anhang A – Aufstellung der Einnahmen", "paid_on": "Eingegangen am", "doc": "Beleg", "payer": "Kunde / Zahler",
        "statement": "Abrechnung", "gross_fee": "brutto {g}, Kommission {f}",
        "no_income": "Keine Einnahmen.",
        "annex_b": "Anhang B – Aufstellung der Ausgaben", "date": "Datum", "no": "Nr.", "supplier": "Lieferant",
        "nature": "Art", "category": "Kategorie", "total": "Total",
        "total_b": "Total (davon Mobiliar und langlebiges Material {v})", "fee_row": "Einbehaltene Kommission auf",
        "no_receipt": "° ohne in ZikosCompta erfassten Beleg. Belege werden 10 Jahre aufbewahrt.",
        "no_costs": "Keine Ausgaben.",
        "cr_title": "Erfolgsrechnung {y}", "bilan_title": "Bilanz per 31.12.{y}",
        "see_bilan": "Aktiven, Passiven sowie Privatbezüge und -einlagen: siehe Bilanz per 31.12.{y}.",
        "see_cr": "Gewinn oder Verlust: siehe Erfolgsrechnung {y}.",
    },
}

# Textes par défaut des documents (modifiables dans Réglages, onglet par langue)
DEFAULT_TEXTS = {
    "fr": {"intro_facture": "Pour le paiement de la facture dans le délai fixé, nous vous remercions d'avance.",
           "intro_devis": "Nous avons le plaisir de vous soumettre l'offre suivante.",
           "closing": "Meilleures salutations"},
    "de": {"intro_facture": "Wir danken Ihnen im Voraus für die fristgerechte Bezahlung der Rechnung.",
           "intro_devis": "Gerne unterbreiten wir Ihnen folgende Offerte.",
           "closing": "Freundliche Grüsse"},
}


def lang(v):
    """Langue valide (le français par défaut)."""
    return v if v in LANGS else "fr"


def text_key(key, lg):
    """Clé du réglage : « intro_facture » en français (compatibilité), « intro_facture_de » sinon."""
    return key if lg == "fr" else f"{key}_{lg}"
