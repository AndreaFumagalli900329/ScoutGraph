COUNTRY_CONFIG: dict[str, dict] = {
    "italy": {
        "ddgs_region": "it-it",
        "domains": ["ultimouomo.com", "tuttomercatoweb.com", "gianlucadimarzio.com", "sport.sky.it"],
        "query_terms": '("caratteristiche tecniche" OR "profilo" OR "analisi" OR "ruolo" OR "stile di gioco")',
    },
    "england": {
        "ddgs_region": "uk-en",
        "domains": ["bbc.com", "skysports.com", "totalfootballanalysis.com", "theguardian.com"],
        "query_terms": '("style of play" OR "scouting report" OR "tactical analysis" OR "player profile")',
    },
    "spain": {
        "ddgs_region": "es-es",
        "domains": ["marca.com", "as.com", "mundodeportivo.com"],
        "query_terms": '("perfil" OR "analisis" OR "estilo de juego" OR "caracteristicas")',
    },
    "germany": {
        "ddgs_region": "de-de",
        "domains": ["kicker.de", "sport1.de", "spox.com"],
        "query_terms": '("spielerprofil" OR "spielweise" OR "analyse" OR "stärken")',
    },
    "france": {
        "ddgs_region": "fr-fr",
        "domains": ["footmercato.net", "rmcsport.bfmtv.com", "sofoot.com"],
        "query_terms": '("profil" OR "analyse" OR "style de jeu" OR "qualités")',
    },
}