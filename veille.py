#!/usr/bin/env python3
"""Veille du matin.

1. Lit les flux RSS listés dans config/sources.txt.
2. Demande à Gemini de choisir les 5 sujets du jour (prompts/1-selection.md).
3. Récupère le texte des articles retenus, puis fait rédiger le rapport
   (prompts/2-redaction.md).
4. Met le rapport en page (config/style.css) et l'envoie sur Telegram.

Aucune dépendance externe : uniquement la bibliothèque standard de Python.

Variables d'environnement :
  GEMINI_API_KEY       clé gratuite Google AI Studio (obligatoire)
  TELEGRAM_BOT_TOKEN   jeton du bot Telegram (obligatoire pour l'envoi)
  TELEGRAM_CHAT_ID     ton identifiant Telegram (obligatoire pour l'envoi)
  GEMINI_MODELS        facultatif, modèles à essayer dans l'ordre, séparés par des virgules
  VEILLE_TZ            facultatif, fuseau horaire (défaut : Europe/Paris)

Options :
  --demo FICHIER.json  met en page un rapport déjà rédigé, sans appeler d'API
  --sans-envoi         génère le rapport sans l'envoyer sur Telegram
"""

from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from zoneinfo import ZoneInfo

RACINE = Path(__file__).resolve().parent
SORTIE = RACINE / "sortie"
HISTORIQUE = RACINE / "state" / "historique.json"
TZ = ZoneInfo(os.environ.get("VEILLE_TZ") or "Europe/Paris")

MODELES_PAR_DEFAUT = "gemini-2.5-flash,gemini-flash-lite-latest,gemini-2.5-flash-lite"
AGENT = "Mozilla/5.0 (compatible; VeilleDuMatin/1.0; +https://github.com)"
FENETRE_HEURES = 36          # âge maximal d'un article retenu
MAX_PAR_FLUX = 12            # articles gardés par flux
MAX_TEXTE_ARTICLE = 9000     # caractères de texte gardés par article
JOURS_HISTORIQUE = 10

JOURS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
MOIS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet",
        "août", "septembre", "octobre", "novembre", "décembre"]

RUBRIQUES = {
    "monde": ("Monde", "r-monde"),
    "toi": ("Pour toi", "r-toi"),
    "horsbulle": ("Hors de ta bulle", "r-horsbulle"),
}
FIABILITE = {
    "tres_solide": (4, "Très solide"),
    "solide": (3, "Solide"),
    "moyenne": (2, "Moyenne"),
    "speculative": (1, "Spéculative"),
}


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def date_longue(d: dt.datetime) -> str:
    return f"{JOURS[d.weekday()]} {d.day} {MOIS[d.month - 1]} {d.year}"


# ---------------------------------------------------------------------------
# Réseau
# ---------------------------------------------------------------------------

def telecharger(url: str, timeout: int = 20) -> bytes | None:
    req = urllib.request.Request(url, headers={
        "User-Agent": AGENT,
        "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, text/html;q=0.9, */*;q=0.8",
        "Accept-Language": "fr,en;q=0.8",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read(4_000_000)
    except Exception as e:  # un flux en panne ne doit jamais bloquer la veille
        log(f"  ! {url} : {e}")
        return None


def post_json(url: str, corps: dict, entetes: dict, timeout: int = 300) -> tuple[int, dict | str]:
    data = json.dumps(corps).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"Content-Type": "application/json", **entetes})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")[:1500]
    except Exception as e:
        return 0, str(e)


# ---------------------------------------------------------------------------
# Lecture des flux RSS / Atom
# ---------------------------------------------------------------------------

def nom_local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def nettoyer(texte: str | None, limite: int | None = None) -> str:
    if not texte:
        return ""
    texte = re.sub(r"<[^>]+>", " ", texte)
    texte = html.unescape(texte)
    texte = re.sub(r"\s+", " ", texte).strip()
    if limite and len(texte) > limite:
        texte = texte[:limite].rsplit(" ", 1)[0] + "…"
    return texte


def lire_date(valeur: str | None) -> dt.datetime | None:
    if not valeur:
        return None
    valeur = valeur.strip()
    try:
        d = parsedate_to_datetime(valeur)
    except (TypeError, ValueError, IndexError):
        try:
            d = dt.datetime.fromisoformat(valeur.replace("Z", "+00:00"))
        except ValueError:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return d


def lire_flux(contenu: bytes, source: str, rubrique: str) -> list[dict]:
    try:
        racine = ET.fromstring(contenu)
    except ET.ParseError as e:
        log(f"  ! {source} : XML illisible ({e})")
        return []

    articles = []
    for el in racine.iter():
        if nom_local(el.tag) not in ("item", "entry"):
            continue
        champs: dict[str, str] = {}
        lien = ""
        for enfant in el:
            nom = nom_local(enfant.tag)
            if nom == "link":
                href = enfant.get("href")
                if href and enfant.get("rel", "alternate") == "alternate":
                    lien = lien or href
                elif not href and enfant.text:
                    lien = lien or enfant.text.strip()
            elif nom in ("title", "description", "summary", "content", "encoded",
                         "pubdate", "published", "updated", "date", "guid"):
                champs.setdefault(nom, (enfant.text or "").strip())
        if not lien and champs.get("guid", "").startswith("http"):
            lien = champs["guid"]
        titre = nettoyer(champs.get("title"))
        if not titre or not lien:
            continue
        extrait = champs.get("description") or champs.get("summary") or champs.get("encoded") or champs.get("content")
        articles.append({
            "titre": titre,
            "url": lien,
            "source": source,
            "rubrique": rubrique,
            "date": lire_date(champs.get("pubdate") or champs.get("published")
                              or champs.get("updated") or champs.get("date")),
            "extrait": nettoyer(extrait, 420),
        })
    return articles


def lire_sources() -> list[tuple[str, str, str]]:
    sources = []
    for ligne in (RACINE / "config" / "sources.txt").read_text(encoding="utf-8").splitlines():
        ligne = ligne.strip()
        if not ligne or ligne.startswith("#"):
            continue
        morceaux = [m.strip() for m in ligne.split("|")]
        if len(morceaux) == 3:
            sources.append((morceaux[0].lower(), morceaux[1], morceaux[2]))
        else:
            log(f"  ! Ligne ignorée dans sources.txt : {ligne}")
    return sources


def cle_url(url: str) -> str:
    p = urllib.parse.urlsplit(url)
    return (p.netloc.lower().removeprefix("www.") + p.path.rstrip("/")).lower()


def collecter(maintenant: dt.datetime, deja_envoyes: set[str]) -> list[dict]:
    limite = maintenant - dt.timedelta(hours=FENETRE_HEURES)
    tous, vus = [], set()
    for rubrique, nom, url in lire_sources():
        contenu = telecharger(url)
        if not contenu:
            continue
        articles = lire_flux(contenu, nom, rubrique)
        dates_connues = [a for a in articles if a["date"]]
        if dates_connues:
            articles = [a for a in dates_connues if a["date"] >= limite]
            articles.sort(key=lambda a: a["date"], reverse=True)
        articles = articles[:MAX_PAR_FLUX]
        gardes = 0
        for a in articles:
            cle = cle_url(a["url"])
            if cle in vus or cle in deja_envoyes:
                continue
            vus.add(cle)
            tous.append(a)
            gardes += 1
        log(f"  {nom} : {gardes} article(s)")
    for i, a in enumerate(tous, 1):
        a["id"] = f"A{i}"
    return tous


# ---------------------------------------------------------------------------
# Texte des articles retenus
# ---------------------------------------------------------------------------

class ExtracteurParagraphes(HTMLParser):
    """Récupère le texte des balises <p>, en ignorant scripts, menus et pieds de page."""

    IGNORER = {"script", "style", "nav", "footer", "header", "aside", "form", "noscript", "figure"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.paragraphes: list[str] = []
        self._ignore = 0
        self._dans_p = 0
        self._courant: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in self.IGNORER:
            self._ignore += 1
        elif tag == "p" and not self._ignore:
            self._dans_p += 1
            self._courant = []

    def handle_endtag(self, tag):
        if tag in self.IGNORER and self._ignore:
            self._ignore -= 1
        elif tag == "p" and self._dans_p:
            self._dans_p -= 1
            texte = re.sub(r"\s+", " ", "".join(self._courant)).strip()
            if len(texte) > 60:
                self.paragraphes.append(texte)

    def handle_data(self, data):
        if self._dans_p and not self._ignore:
            self._courant.append(data)


def texte_article(url: str) -> str:
    contenu = telecharger(url, timeout=25)
    if not contenu:
        return ""
    brut = contenu.decode("utf-8", "replace")
    p = ExtracteurParagraphes()
    try:
        p.feed(brut)
    except Exception:
        return ""
    texte = "\n".join(p.paragraphes)
    return texte[:MAX_TEXTE_ARTICLE]


# ---------------------------------------------------------------------------
# Gemini
# ---------------------------------------------------------------------------

def extraire_json(texte: str) -> dict:
    texte = texte.strip()
    texte = re.sub(r"^```(?:json)?\s*|\s*```$", "", texte)
    try:
        return json.loads(texte)
    except json.JSONDecodeError:
        debut, fin = texte.find("{"), texte.rfind("}")
        if debut >= 0 and fin > debut:
            return json.loads(texte[debut:fin + 1])
        raise


def gemini(prompt: str, etape: str) -> dict:
    cle = os.environ.get("GEMINI_API_KEY")
    if not cle:
        raise RuntimeError("GEMINI_API_KEY manquante (secret GitHub non défini).")
    modeles = [m.strip() for m in (os.environ.get("GEMINI_MODELS") or MODELES_PAR_DEFAUT).split(",") if m.strip()]
    corps = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "temperature": 0.5,
            "maxOutputTokens": 60000,
        },
    }
    erreurs = []
    for modele in modeles:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{modele}:generateContent"
        for essai in range(1, 4):
            log(f"  Gemini ({etape}) : {modele}, essai {essai}")
            code, rep = post_json(url, corps, {"x-goog-api-key": cle})
            if code == 200 and isinstance(rep, dict):
                try:
                    parties = rep["candidates"][0]["content"]["parts"]
                    texte = "".join(p.get("text", "") for p in parties if not p.get("thought"))
                    return extraire_json(texte)
                except (KeyError, IndexError, json.JSONDecodeError, TypeError) as e:
                    erreurs.append(f"{modele} : réponse inexploitable ({e})")
                    continue
            erreurs.append(f"{modele} : HTTP {code} {str(rep)[:300]}")
            log(f"    {modele} : HTTP {code} {str(rep)[:200]}")
            if code in (429, 500, 502, 503, 504, 0):
                time.sleep(15 * essai)
                continue
            break  # 400, 403, 404 : inutile d'insister, on passe au modèle suivant
    raise RuntimeError("Gemini n'a pas répondu correctement.\n" + "\n".join(erreurs[-6:]))


def remplir(modele: str, valeurs: dict[str, str]) -> str:
    for cle, val in valeurs.items():
        modele = modele.replace("{{" + cle + "}}", val)
    return modele


# ---------------------------------------------------------------------------
# Historique (évite de renvoyer les mêmes sujets plusieurs jours de suite)
# ---------------------------------------------------------------------------

def charger_historique() -> dict:
    try:
        return json.loads(HISTORIQUE.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {"envois": []}


def enregistrer_historique(hist: dict, aujourd_hui: dt.date, rapport: dict) -> None:
    limite = (aujourd_hui - dt.timedelta(days=JOURS_HISTORIQUE)).isoformat()
    envois = [e for e in hist.get("envois", []) if e.get("date", "") >= limite]
    for s in rapport["sujets"] + rapport.get("breves", []):
        envois.append({"date": aujourd_hui.isoformat(), "titre": s.get("titre", ""),
                       "urls": [src["url"] for src in s.get("sources", [])]})
    HISTORIQUE.parent.mkdir(exist_ok=True)
    HISTORIQUE.write_text(json.dumps({"envois": envois}, ensure_ascii=False, indent=1), encoding="utf-8")


# ---------------------------------------------------------------------------
# Les deux étapes de rédaction
# ---------------------------------------------------------------------------

def generer_rapport(maintenant: dt.datetime) -> dict:
    hist = charger_historique()
    deja_urls = {cle_url(u) for e in hist.get("envois", []) for u in e.get("urls", [])}
    deja_titres = [f"- {e['date']} : {e['titre']}" for e in hist.get("envois", []) if e.get("titre")]

    log("Lecture des flux…")
    articles = collecter(maintenant, deja_urls)
    if len(articles) < 8:
        raise RuntimeError(f"Seulement {len(articles)} article(s) récupéré(s) : les flux sont peut-être en panne.")
    par_id = {a["id"]: a for a in articles}

    interets = (RACINE / "config" / "interets.md").read_text(encoding="utf-8")
    lignes = []
    for a in articles:
        quand = a["date"].astimezone(TZ).strftime("%d/%m %Hh%M") if a["date"] else "date inconnue"
        lignes.append(f"{a['id']} | {a['rubrique']} | {a['source']} | {quand} | {a['titre']} | {a['extrait']}")

    log(f"Sélection parmi {len(articles)} articles…")
    p1 = remplir((RACINE / "prompts" / "1-selection.md").read_text(encoding="utf-8"), {
        "DATE": date_longue(maintenant),
        "INTERETS": interets,
        "DEJA_VUS": "\n".join(deja_titres[-60:]) or "Aucun.",
        "ARTICLES": "\n".join(lignes),
    })
    choix = gemini(p1, "sélection")

    sujets = []
    for s in choix.get("sujets", []):
        ids = [i for i in s.get("ids", []) if i in par_id][:3]
        if ids:
            sujets.append({"rubrique": s.get("rubrique", "monde"), "theme": s.get("theme", ""),
                           "angle": s.get("angle", ""), "ids": ids})
    breves = [[i for i in b.get("ids", []) if i in par_id][:2] for b in choix.get("breves", [])]
    breves = [b for b in breves if b][:3]
    if len(sujets) < 3:
        raise RuntimeError(f"La sélection ne contient que {len(sujets)} sujet(s) exploitable(s).")

    log("Lecture des articles retenus…")
    blocs = []
    for n, s in enumerate(sujets, 1):
        partie = [f"### Sujet {n} (rubrique : {s['rubrique']}, thème : {s['theme']})", f"Angle : {s['angle']}"]
        for j, i in enumerate(s["ids"]):
            a = par_id[i]
            texte = texte_article(a["url"]) if j < 2 else ""
            partie.append(f"\nArticle {i} : {a['titre']}\nSource : {a['source']}\nExtrait : {a['extrait']}")
            partie.append(f"Texte récupéré :\n{texte}" if texte else "Texte récupéré : aucun (seul l'extrait est disponible).")
        blocs.append("\n".join(partie))
    blocs_breves = []
    for n, ids in enumerate(breves, 1):
        a = par_id[ids[0]]
        blocs_breves.append(f"Brève {n} : {a['titre']} ({a['source']}). {a['extrait']}")

    log("Rédaction…")
    p2 = remplir((RACINE / "prompts" / "2-redaction.md").read_text(encoding="utf-8"), {
        "DATE": date_longue(maintenant),
        "INTERETS": interets,
        "SUJETS": "\n\n".join(blocs),
        "BREVES": "\n".join(blocs_breves) or "Aucune brève aujourd'hui : renvoie une liste vide.",
    })
    texte = gemini(p2, "rédaction")

    # Les sources et les rubriques viennent du script, jamais du modèle : pas de lien inventé.
    rapport = {"fil": texte.get("fil", ""), "sujets": [], "breves": []}
    for s, r in zip(sujets, texte.get("sujets", [])):
        r["rubrique"] = s["rubrique"] if s["rubrique"] in RUBRIQUES else "monde"
        r["theme"] = s["theme"]
        r["sources"] = [{"nom": par_id[i]["source"], "url": par_id[i]["url"]} for i in s["ids"]]
        rapport["sujets"].append(r)
    for ids, r in zip(breves, texte.get("breves", [])):
        r["sources"] = [{"nom": par_id[i]["source"], "url": par_id[i]["url"]} for i in ids]
        rapport["breves"].append(r)
    rapport["nb_articles_lus"] = len(articles)
    return rapport


# ---------------------------------------------------------------------------
# Mise en page
# ---------------------------------------------------------------------------

def e(texte) -> str:
    return html.escape(str(texte or ""), quote=True)


def paragraphes(texte: str) -> str:
    morceaux = [m.strip() for m in re.split(r"\n\s*\n|\n", str(texte or "")) if m.strip()]
    return "".join(f"<p>{e(m)}</p>" for m in morceaux)


def mots(*textes) -> int:
    return sum(len(str(t or "").split()) for t in textes)


def minutes(nb_mots: int) -> int:
    return max(1, round(nb_mots / 230))


def libelle_rubrique(s: dict) -> str:
    nom, _ = RUBRIQUES.get(s.get("rubrique"), RUBRIQUES["monde"])
    theme = s.get("theme")
    if not theme:
        return nom
    # « Échecs » devient « échecs », mais « IA » ou « VTT » gardent leurs majuscules
    if len(theme) > 1 and theme[1].islower():
        theme = theme[0].lower() + theme[1:]
    return f"{nom}, {theme}"


def bloc_sujet(n: int, s: dict) -> str:
    _, classe = RUBRIQUES.get(s.get("rubrique"), RUBRIQUES["monde"])
    niveau, libelle = FIABILITE.get(str(s.get("fiabilite", "")).lower().replace("è", "e").replace(" ", "_"),
                                    (2, "Moyenne"))
    crans = "".join(f'<span class="{"plein" if i < niveau else ""}"></span>' for i in range(4))

    sources = s.get("sources", [])
    liens = ", ".join(f'<a href="{e(src["url"])}">{e(src["nom"])}</a>' for src in sources)
    visible = mots(s.get("flash"), s.get("synthese"), s.get("pour_toi"), s.get("verdict"))

    acteurs = "".join(
        f"<li><b>{e(a.get('nom'))}</b> : {e(a.get('qui'))}</li>" for a in s.get("acteurs", []) if a.get("nom"))
    notions = "".join(
        f'<div class="notion"><dt>{e(x.get("terme"))}</dt><dd>{e(x.get("definition"))}'
        + (f'<p class="analogie">{e(x.get("analogie"))}</p>' if x.get("analogie") else "")
        + (f'<p class="exemple">Exemple : {e(x.get("exemple"))}</p>' if x.get("exemple") else "")
        + "</dd></div>"
        for x in s.get("notions", []) if x.get("terme"))

    plis = []
    if s.get("contexte") or acteurs:
        plis.append(("Contexte et acteurs",
                     paragraphes(s.get("contexte")) + (f'<ul class="acteurs">{acteurs}</ul>' if acteurs else "")))
    if notions:
        plis.append(("Les notions à connaître", f"<dl>{notions}</dl>"))
    if s.get("ce_qui_change") or s.get("implications"):
        plis.append(("Ce qui change vraiment",
                     (f"<h4>Les faits, sans le marketing</h4>{paragraphes(s.get('ce_qui_change'))}" if s.get("ce_qui_change") else "")
                     + (f"<h4>Et ensuite</h4>{paragraphes(s.get('implications'))}" if s.get("implications") else "")))
    if s.get("limites"):
        plis.append(("Limites et angles morts", paragraphes(s.get("limites"))))
    html_plis = "".join(f'<details><summary>{e(t)}</summary><div class="pli">{c}</div></details>' for t, c in plis)

    return f"""
<article class="sujet {classe}" id="sujet-{n}">
  <p class="rubrique">{e(libelle_rubrique(s))}</p>
  <h2>{e(s.get("titre"))}</h2>
  <p class="source">D'après {liens or "sources non précisées"}, {minutes(visible)} min de lecture</p>
  <p class="flash">{e(s.get("flash"))}</p>
  <div class="fiabilite">
    <div class="crans" aria-hidden="true">{crans}</div>
    <div>Fiabilité : <b>{e(libelle)}</b></div>
    <div class="pourquoi-fiab">{e(s.get("fiabilite_raison"))}</div>
  </div>
  <div class="synthese">{paragraphes(s.get("synthese"))}</div>
  <aside class="pour-toi">
    <h3>Pour toi</h3>
    {paragraphes(s.get("pour_toi"))}
    {f'<p><b>Verdict :</b> {e(s.get("verdict"))}</p>' if s.get("verdict") else ""}
  </aside>
  {html_plis}
</article>"""


def mettre_en_page(rapport: dict, maintenant: dt.datetime) -> str:
    css = (RACINE / "config" / "style.css").read_text(encoding="utf-8")
    sujets = rapport.get("sujets", [])

    sommaire = "".join(f"""
    <li class="{RUBRIQUES.get(s.get('rubrique'), RUBRIQUES['monde'])[1]}"><a href="#sujet-{n}">
      <span class="barre"></span>
      <span class="rubrique">{e(libelle_rubrique(s))}</span>
      <span class="t">{e(s.get('titre'))}</span>
      <span class="f">{e(s.get('flash'))}</span>
    </a></li>""" for n, s in enumerate(sujets, 1))
    total = minutes(sum(mots(s.get("flash"), s.get("synthese"), s.get("pour_toi"), s.get("verdict")) for s in sujets))

    breves = ""
    if rapport.get("breves"):
        items = "".join(
            f"<li><b>{e(b.get('titre'))}</b>{e(b.get('texte'))} "
            f"<span class=\"src\">{', '.join(f'<a href=\"{e(x['url'])}\">{e(x['nom'])}</a>' for x in b.get('sources', []))}</span></li>"
            for b in rapport["breves"])
        breves = f'<section class="breves"><h2>En bref</h2><ul>{items}</ul></section>'

    nb = rapport.get("nb_articles_lus")
    lus = f"{nb} articles parcourus, " if nb else ""

    return f"""<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>Veille du {e(date_longue(maintenant))}</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Archivo:wdth,wght@62..125,400..800&family=Literata:ital,opsz,wght@0,7..72,400..700;1,7..72,400..700&display=swap" rel="stylesheet">
<style>
{css}
</style>
</head>
<body>
<main class="page">
  <header class="entete"><strong>Veille du matin</strong><span>{e(date_longue(maintenant).capitalize())}</span></header>
  <p class="fil">{e(rapport.get("fil"))}</p>
  <ol class="sommaire">{sommaire}
  </ol>
  <p class="duree">L'essentiel se lit en {total} minutes. Chaque sujet se déplie si tu veux creuser.</p>
  {"".join(bloc_sujet(n, s) for n, s in enumerate(sujets, 1))}
  {breves}
  <footer class="pied">
    <p>{lus}5 retenus. Généré le {maintenant.strftime("%d/%m/%Y à %Hh%M")}.</p>
    <p>Rédigé par une IA à partir des sources citées : vérifie les détails importants dans les articles d'origine.</p>
  </footer>
</main>
<script>
  window.addEventListener("beforeprint", function () {{
    document.querySelectorAll("details").forEach(function (d) {{ d.open = true; }});
  }});
</script>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# Telegram
# ---------------------------------------------------------------------------

def telegram(methode: str, champs: dict, fichier: tuple[str, bytes] | None = None) -> None:
    jeton = os.environ.get("TELEGRAM_BOT_TOKEN")
    url = f"https://api.telegram.org/bot{jeton}/{methode}"
    if fichier:
        frontiere = uuid.uuid4().hex
        corps = b""
        for k, v in champs.items():
            corps += (f"--{frontiere}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n").encode("utf-8")
        nom, contenu = fichier
        corps += (f"--{frontiere}\r\nContent-Disposition: form-data; name=\"document\"; filename=\"{nom}\"\r\n"
                  f"Content-Type: text/html\r\n\r\n").encode("utf-8") + contenu + f"\r\n--{frontiere}--\r\n".encode()
        req = urllib.request.Request(url, data=corps, method="POST",
                                     headers={"Content-Type": f"multipart/form-data; boundary={frontiere}"})
    else:
        req = urllib.request.Request(url, data=json.dumps(champs).encode("utf-8"), method="POST",
                                     headers={"Content-Type": "application/json"})
    # Une coupure réseau passagère ne doit pas faire échouer la veille : on réessaie quelques fois.
    derniere = ""
    for essai in range(1, 5):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                r.read()
            return
        except urllib.error.HTTPError as err:
            corps_err = err.read().decode("utf-8", "replace")[:300]
            derniere = f"HTTP {err.code} {corps_err}"
            if err.code not in (429, 500, 502, 503, 504):
                break  # 400, 401, 403… : réessayer ne servirait à rien
            if err.code == 429:
                time.sleep(10 * essai)
        except Exception as err:  # connexion coupée, délai dépassé…
            derniere = str(err)
        log(f"  Telegram {methode} : essai {essai} échoué ({derniere[:120]})")
        time.sleep(5 * essai)
    raise RuntimeError(f"Telegram {methode} : {derniere}")


def envoyer(rapport: dict, page: str, nom_fichier: str, maintenant: dt.datetime) -> None:
    if not (os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("TELEGRAM_CHAT_ID")):
        raise RuntimeError("TELEGRAM_BOT_TOKEN ou TELEGRAM_CHAT_ID manquant.")
    chat = os.environ["TELEGRAM_CHAT_ID"]
    t = html.escape
    lignes = [f"<b>Veille du {t(date_longue(maintenant))}</b>", "", t(rapport.get("fil", ""))]
    for n, s in enumerate(rapport["sujets"], 1):
        lignes += ["", f"<b>{n}. {t(s.get('titre', ''))}</b>", t(s.get("flash", ""))]
    lignes += ["", "Le rapport complet est dans le fichier ci-dessous."]
    message = "\n".join(lignes)
    if len(message) > 4000:
        message = message[:3990] + "…"
    telegram("sendMessage", {"chat_id": chat, "text": message, "parse_mode": "HTML",
                             "disable_web_page_preview": True})
    telegram("sendDocument", {"chat_id": chat}, (nom_fichier, page.encode("utf-8")))


def signaler_erreur(raison: str) -> None:
    if os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("TELEGRAM_CHAT_ID"):
        try:
            telegram("sendMessage", {
                "chat_id": os.environ["TELEGRAM_CHAT_ID"],
                "text": "La veille de ce matin n'a pas pu être générée.\n\n" + raison[:3000]
                        + "\n\nRelance-la depuis l'onglet Actions de ton dépôt GitHub.",
                "disable_web_page_preview": True})
        except Exception as e:
            log(f"Impossible de prévenir sur Telegram : {e}")


# ---------------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(description="Veille du matin")
    ap.add_argument("--demo", help="met en page un rapport JSON existant, sans appel d'API")
    ap.add_argument("--sans-envoi", action="store_true", help="ne pas envoyer sur Telegram")
    args = ap.parse_args()

    maintenant = dt.datetime.now(TZ)
    SORTIE.mkdir(exist_ok=True)
    nom_fichier = f"veille-{maintenant.strftime('%Y-%m-%d')}.html"

    try:
        if args.demo:
            rapport = json.loads(Path(args.demo).read_text(encoding="utf-8"))
        else:
            rapport = generer_rapport(maintenant)
        page = mettre_en_page(rapport, maintenant)
        (SORTIE / nom_fichier).write_text(page, encoding="utf-8")
        (SORTIE / "rapport.json").write_text(json.dumps(rapport, ensure_ascii=False, indent=1, default=str),
                                              encoding="utf-8")
        log(f"Rapport écrit : sortie/{nom_fichier}")
        if not args.sans_envoi and not args.demo:
            envoyer(rapport, page, nom_fichier, maintenant)
            log("Envoyé sur Telegram.")
        if not args.demo:
            enregistrer_historique(charger_historique(), maintenant.date(), rapport)
    except Exception as err:
        log(f"ÉCHEC : {err}")
        if not args.demo and not args.sans_envoi:
            signaler_erreur(str(err))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
