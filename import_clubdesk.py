"""Import d'un export CSV ClubDesk (journal) dans ZikosCompta.
Depuis l'app : Réglages → Importer depuis ClubDesk. En ligne de commande :
  python import_clubdesk.py <nom_utilisateur> chemin/export.csv
- R-xxxx -> factures (positions regroupées), Z-xxxx -> date de paiement, B-xxx -> frais
- les factures avec « Ristourne » sont importées comme annulées
- les clients sont créés par nom (adresses à compléter ensuite dans l'app)
- refusé si le compte contient déjà des factures ou des frais (pas de doublons)
"""
import csv
import io
import math
import sqlite3
import sys
from datetime import datetime, timedelta

EXP_MAP = {"6210": "carburant", "4450": "transport", "4452": "repas", "6000": "local",
           "1520": "investissement", "1510": "investissement", "6700": "logiciel"}
# Classe d'amortissement des immobilisations importées (plan comptable PME)
ASSET_MAP = {"1520": "informatique", "1510": "mobilier"}
COLUMNS = ("Date", "Justificatif", "Type", "Texte", "Débit (Numéro)", "Crédit (Numéro)", "Montant (CHF)")
MAX_ROWS = 5000  # au-delà, chaque page du compte ralentirait tout le serveur
INTRO_FACTURE = "Pour le paiement de la facture dans le délai fixé, nous vous remercions d'avance."


class ImportRefused(ValueError):
    """Fichier refusé : le message est affichable tel quel."""


def iso(d):
    day = datetime.strptime(d.strip(), "%d.%m.%Y").date()
    if not 1900 <= day.year <= 2100:
        raise ValueError("date")
    return day.isoformat()


def amount(s):
    v = float(s.replace("'", "").strip()) if s and s.strip() else 0.0
    if not math.isfinite(v):
        raise ValueError("montant")
    return v


def split(text):
    """'Motif (Client)' -> ('Motif', 'Client')"""
    if text.endswith(")") and " (" in text:
        i = text.rfind(" (")
        return text[:i].strip(), text[i + 2:-1].strip()
    return text.strip(), ""


def decode(raw):
    """ClubDesk exporte en Windows-1252 ; accepte aussi l'UTF-8 (fichier réenregistré)."""
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252")


def import_csv(con, text):
    """Importe le journal ClubDesk (texte CSV) dans la base du compte `con`, en une transaction.
    Renvoie un dict de compteurs. Lève ImportRefused (message affichable) si le fichier n'est pas reconnu."""
    if con.execute("SELECT COUNT(*) FROM documents").fetchone()[0] or con.execute("SELECT COUNT(*) FROM expenses").fetchone()[0]:
        raise ImportRefused("Ce compte contient déjà des factures ou des frais : import annulé (évite les doublons).")
    reader = csv.DictReader(io.StringIO(text, newline=""), delimiter=";")
    missing = [c for c in COLUMNS if c not in (reader.fieldnames or [])]
    if missing:
        raise ImportRefused("Fichier non reconnu comme export ClubDesk (colonnes manquantes : " + ", ".join(missing) + ").")

    invoices, payments, expenses = {}, {}, []
    try:
        for n, r in enumerate(reader, 1):
            if n > MAX_ROWS:
                raise ImportRefused(f"Fichier trop long : {MAX_ROWS} lignes au maximum.")
            j, typ, text_ = (r["Justificatif"] or "").strip(), r["Type"] or "", r["Texte"] or ""
            if len(j) > 30 or len(text_) > 500:
                raise ImportRefused("Ligne trop longue : 30 caractères pour le justificatif et 500 pour le texte au maximum.")
            cr, val = r["Crédit (Numéro)"] or "", amount(r["Montant (CHF)"])
            if j.startswith("Z-"):
                payments[j[2:]] = iso(r["Date"])
            elif j.startswith("B-"):
                debit = r["Débit (Numéro)"]
                expenses.append((j, iso(r["Date"]), text_.strip(), EXP_MAP.get(debit, "autre"), val, ASSET_MAP.get(debit)))
            elif j.startswith("R-"):
                inv = invoices.setdefault(j[2:], {"lines": [], "cancelled": False, "date": None, "first": iso(r["Date"]),
                                                  "title": None, "client": None})
                if text_.startswith("Ristourne:"):
                    inv["cancelled"] = True
                    continue
                if typ == "Facture (collective)" or (typ == "Facture" and inv["title"] is None):
                    inv["date"] = inv["date"] or iso(r["Date"])
                    inv["title"], inv["client"] = split(text_)
                if typ != "Facture (collective)" and val:
                    desc = split(text_)[0] if typ == "Facture (position de collecte)" else "Performance musicale"
                    cat = "prestation" if cr.startswith("3") else "defraiement"
                    inv["lines"].append((desc, val, cat))
        if not invoices and not expenses:
            raise ImportRefused("Aucune facture (R-…) ni frais (B-…) trouvés dans ce fichier.")

        clients = {}
        for num, inv in sorted(invoices.items()):
            name = inv["client"] or "Client inconnu"
            if name not in clients:
                clients[name] = con.execute("INSERT INTO clients (name, country) VALUES (?, 'CH')", (name,)).lastrowid
            doc_date = inv["date"] or inv["first"]
            paid = payments.get(num)
            status = "annulee" if inv["cancelled"] else ("payee" if paid else "envoyee")
            due = (datetime.fromisoformat(doc_date) + timedelta(days=30)).date().isoformat()
            did = con.execute("""INSERT INTO documents (kind, number, client_id, title, doc_date, due_date, intro, status, paid_date)
                VALUES ('facture',?,?,?,?,?,?,?,?)""", (num, clients[name], inv["title"] or "Facture", doc_date, due,
                INTRO_FACTURE, status, paid if status == "payee" else None)).lastrowid
            for pos, (desc, val, cat) in enumerate(inv["lines"], 1):
                con.execute("INSERT INTO lines (doc_id,pos,description,qty,unit_price,category) VALUES (?,?,?,1,?,?)",
                            (did, pos, desc, val, cat))
        for e in expenses:
            con.execute("INSERT INTO expenses (number,exp_date,description,category,amount,asset_class) VALUES (?,?,?,?,?,?)", e)

        nums = [int(n) for n in invoices if n.isdigit()]
        if nums:
            con.execute("UPDATE settings SET value=? WHERE key='next_invoice'", (str(max(nums) + 1),))
        exp_nums = [int(e[0][2:]) for e in expenses if e[0][2:].isdigit()]
        if exp_nums:
            con.execute("UPDATE settings SET value=? WHERE key='next_expense'", (str(max(exp_nums) + 1),))
        con.commit()
    except ImportRefused:
        con.rollback()
        raise
    except (ValueError, KeyError) as e:  # date ou montant illisible
        con.rollback()
        raise ImportRefused(f"Ligne illisible dans le fichier ({e}) : rien n'a été importé.")
    except Exception:
        con.rollback()
        raise
    return {"clients": len(clients), "factures": len(invoices), "paiements": len(payments), "frais": len(expenses)}


def main(username, path):
    import app as A
    auth = sqlite3.connect(A.AUTH_DB)
    row = auth.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()
    if not row:
        sys.exit(f"Compte « {username} » introuvable.")
    A.init_user_data(row[0])
    con = sqlite3.connect(A.user_db_path(row[0]))
    with open(path, "rb") as f:
        try:
            n = import_csv(con, decode(f.read()))
        except ImportRefused as e:
            sys.exit(str(e))
    print(f"{n['clients']} clients, {n['factures']} factures, {n['paiements']} paiements, {n['frais']} frais importés.")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2])
