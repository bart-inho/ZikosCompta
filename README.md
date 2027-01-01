<p align="center"><img src="assets/icon.png" width="120" alt=""></p>

# ZikosCompta

La compta simple des musicien·ne·s indépendant·e·s en Suisse : tableau de bord, factures avec QR-facture,
devis, frais avec justificatifs, bilan en un clic. Les données restent sur ton ordinateur.

## Installer (sans terminal)

Télécharge le fichier de ton système dans les [Releases](../../releases), puis :

- **macOS** : dézippe, glisse `ZikosCompta.app` dans Applications. Au premier lancement, clic droit → Ouvrir
  (l'app n'est pas signée par Apple).
- **Windows** : dézippe, lance `ZikosCompta.exe`. Si SmartScreen s'affiche : « Informations complémentaires » →
  « Exécuter quand même » (l'app n'est pas signée).
- **Linux** : `tar -xzf ZikosCompta-Linux.tar.gz && ./ZikosCompta`

Une petite fenêtre s'ouvre et le navigateur affiche l'app sur `http://localhost:8765`. Garde la fenêtre
ouverte pendant que tu travailles ; « Quitter » arrête tout.

Au premier lancement, crée un profil : juste un nom, sans mot de passe. Un profil par band ou activité,
chacun avec ses propres clients, factures et frais ; « Changer de profil » dans le menu pour passer de l'un à l'autre.
Les données sont protégées par ta session et ton ordinateur : verrouille-le et active le chiffrement du disque
(FileVault sur macOS, BitLocker sur Windows).

Les données (bases SQLite et justificatifs) sont dans :

| Système | Dossier |
|---|---|
| macOS | `~/Library/Application Support/ZikosCompta` |
| Windows | `%APPDATA%\ZikosCompta` |
| Linux | `~/.local/share/ZikosCompta` |

Le bouton « Dossier des données » de la fenêtre l'ouvre directement. Sauvegarde ce dossier régulièrement.

## Lancer depuis le code

Python 3.10 ou plus récent :

```bash
python -m pip install -r requirements.txt
python zikos.py
```

Depuis le code, les données sont dans `data/` à côté des sources. `python zikos.py --console` lance sans fenêtre.

Tests (base temporaire, `data/` n'est pas ouvert) : `python tests/test_continuite.py` (comptes d'une année à l'autre) et
`python tests/test_factures.py` (factures, QR code, PDF, affichage téléphone).

Vérifier la sécurité du mode en ligne (sessions, confirmations, IBAN figé, `/admin`) : `python tests/test_securite.py`

Clôture d'un exercice (page Bilan, une fois l'année terminée : elle passe en lecture seule avec les précédentes, jusqu'à
« Rouvrir l'exercice ») : `python tests/test_cloture.py`

Matériel cassé ou plus utilisé : lien « Cassé ou plus utilisé ? » dans la page Matériel. L'amortissement s'arrête et la valeur restante passe en charge
l'année de la sortie (testé par les deux tests de comptes ci-dessus).

## Compiler l'exécutable

```bash
python -m pip install -r requirements.txt -r requirements-build.txt
python build.py
```

Le résultat est dans `dist/`. PyInstaller compile seulement pour le système sur lequel il tourne. Pour les trois
systèmes, pousse un tag `v…` : la GitHub Action [build.yml](.github/workflows/build.yml) publie une Release avec
macOS, Windows et Linux.

L'icône est dessinée par [assets/make_icon.py](assets/make_icon.py) (nécessite Pillow) ; les fichiers produits
sont déjà dans le dépôt.

## Héberger en ligne

Pour plusieurs comptes sur un serveur (Raspberry Pi, VPS…) derrière Cloudflare : voir [deploy/README.md](deploy/README.md).
Comptes en ligne de commande : `python manage.py` (ajout, invitation, réinitialisation, suppression).

## Deux modes, un seul code

| | Logiciel local (`zikos.py`, exécutable) | En ligne (`deploy/`) |
|---|---|---|
| Accès | profils sans mot de passe | mot de passe + 2FA, passkeys en option |
| Comptes | créés dans l'app | sur invitation, gérés dans `/admin` ou avec `manage.py` |
| Changement d'IBAN, de coordonnées, de mot de passe | libre | confirmé par passkey (sinon code 2FA), alerte par e-mail |
| Maintenance (site fermé aux utilisateurs) | non | bouton dans `/admin` ou `manage.py maintenance on` |
| Déconnexion auto | non | après 30 min d'inactivité |
| Données personnelles | tout reste sur l'ordinateur | page `/confidentialite`, suppression du compte dans Réglages |

Le mode local est activé par `ZIKOS_LOCAL=1` (fait par `zikos.py`). Toutes les autres fonctionnalités sont communes.
Dans les deux modes, chaque profil ou compte a sa propre base de données. En local, le serveur n'écoute que sur
`127.0.0.1` et refuse tout autre nom d'hôte. Un compte avec mot de passe (copié depuis le serveur, par exemple)
garde son mot de passe et son code 2FA en local.

## Soutenir le projet

ZikosCompta est gratuit et open source. Un don aide à payer le serveur et le nom de domaine :
[paypal.me/bartanhorn](https://paypal.me/bartanhorn)

## Licence

[GNU AGPL-3.0](LICENSE). Tu peux utiliser, modifier et redistribuer ZikosCompta. Si tu distribues une version
modifiée ou la proposes en ligne, tu dois publier son code sous la même licence.

ZikosCompta aide à tenir sa comptabilité mais ne remplace pas un conseil fiscal : en cas de doute, fais relire
tes comptes par une fiduciaire.
