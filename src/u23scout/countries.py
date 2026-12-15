"""Códigos de país do FotMob (trigramas da FIFA) e do Transfermarkt (nomes) convertidos para os códigos das bandeiras.

O FotMob identifica a seleção de cada jogador pelo trigrama da FIFA, que nem sempre coincide com o ISO 3166-1
alpha-3 (Alemanha é GER e não DEU). As nações do Reino Unido têm bandeira própria (GB-ENG, GB-SCT, GB-WLS); a
Irlanda do Norte não tem emoji próprio e fica com a do Reino Unido.
"""

from __future__ import annotations

FIFA_TO_ISO2: dict[str, str] = {
    "AFG": "AF", "ALB": "AL", "ALG": "DZ", "ASA": "AS", "AND": "AD", "ANG": "AO", "AIA": "AI", "ATG": "AG",
    "ARG": "AR", "ARM": "AM", "ARU": "AW", "AUS": "AU", "AUT": "AT", "AZE": "AZ", "BAH": "BS", "BHR": "BH",
    "BAN": "BD", "BRB": "BB", "BLR": "BY", "BEL": "BE", "BLZ": "BZ", "BEN": "BJ", "BER": "BM", "BHU": "BT",
    "BOL": "BO", "BIH": "BA", "BOT": "BW", "BRA": "BR", "VGB": "VG", "BRU": "BN", "BUL": "BG", "BFA": "BF",
    "BDI": "BI", "CAM": "KH", "CMR": "CM", "CAN": "CA", "CPV": "CV", "CAY": "KY", "CTA": "CF", "CHA": "TD",
    "CHI": "CL", "CHN": "CN", "TPE": "TW", "COL": "CO", "COM": "KM", "CGO": "CG", "COD": "CD", "COK": "CK",
    "CRC": "CR", "CRO": "HR", "CUB": "CU", "CUW": "CW", "CYP": "CY", "CZE": "CZ", "DEN": "DK", "DJI": "DJ",
    "DMA": "DM", "DOM": "DO", "ECU": "EC", "EGY": "EG", "SLV": "SV", "ENG": "GB-ENG", "EQG": "GQ", "ERI": "ER",
    "EST": "EE", "SWZ": "SZ", "ETH": "ET", "FRO": "FO", "FIJ": "FJ", "FIN": "FI", "FRA": "FR", "GAB": "GA",
    "GAM": "GM", "GEO": "GE", "GER": "DE", "GHA": "GH", "GIB": "GI", "GRE": "GR", "GRN": "GD", "GUM": "GU",
    "GUA": "GT", "GUI": "GN", "GNB": "GW", "GUY": "GY", "HAI": "HT", "HON": "HN", "HKG": "HK", "HUN": "HU",
    "ISL": "IS", "IND": "IN", "IDN": "ID", "IRN": "IR", "IRQ": "IQ", "ISR": "IL", "ITA": "IT", "CIV": "CI",
    "JAM": "JM", "JPN": "JP", "JOR": "JO", "KAZ": "KZ", "KEN": "KE", "PRK": "KP", "KOR": "KR", "KOS": "XK",
    "KUW": "KW", "KGZ": "KG", "LAO": "LA", "LVA": "LV", "LBN": "LB", "LES": "LS", "LBR": "LR", "LBY": "LY",
    "LIE": "LI", "LTU": "LT", "LUX": "LU", "MAC": "MO", "MAD": "MG", "MWI": "MW", "MAS": "MY", "MDV": "MV",
    "MLI": "ML", "MLT": "MT", "MTN": "MR", "MRI": "MU", "MEX": "MX", "MDA": "MD", "MNG": "MN", "MNE": "ME",
    "MSR": "MS", "MAR": "MA", "MOZ": "MZ", "MYA": "MM", "NAM": "NA", "NEP": "NP", "NED": "NL", "NCL": "NC",
    "NZL": "NZ", "NCA": "NI", "NIG": "NE", "NGA": "NG", "MKD": "MK", "NIR": "GB", "NOR": "NO", "OMA": "OM",
    "PAK": "PK", "PLE": "PS", "PAN": "PA", "PNG": "PG", "PAR": "PY", "PER": "PE", "PHI": "PH", "POL": "PL",
    "POR": "PT", "PUR": "PR", "QAT": "QA", "IRL": "IE", "ROU": "RO", "RUS": "RU", "RWA": "RW", "SKN": "KN",
    "LCA": "LC", "VIN": "VC", "SAM": "WS", "SMR": "SM", "STP": "ST", "KSA": "SA", "SCO": "GB-SCT", "SEN": "SN",
    "SRB": "RS", "SEY": "SC", "SLE": "SL", "SIN": "SG", "SVK": "SK", "SVN": "SI", "SOL": "SB", "SOM": "SO",
    "RSA": "ZA", "SSD": "SS", "ESP": "ES", "SRI": "LK", "SDN": "SD", "SUR": "SR", "SWE": "SE", "SUI": "CH",
    "SYR": "SY", "TAH": "PF", "TJK": "TJ", "TAN": "TZ", "THA": "TH", "TLS": "TL", "TOG": "TG", "TGA": "TO",
    "TRI": "TT", "TUN": "TN", "TUR": "TR", "TKM": "TM", "TCA": "TC", "UGA": "UG", "UKR": "UA", "UAE": "AE",
    "USA": "US", "URU": "UY", "UZB": "UZ", "VAN": "VU", "VEN": "VE", "VIE": "VN", "VIR": "VI", "WAL": "GB-WLS",
    "YEM": "YE", "ZAM": "ZM", "ZIM": "ZW",
    # Territórios fora da FIFA que aparecem como naturalidade desportiva.
    "GLP": "GP", "MTQ": "MQ", "GUF": "GF", "REU": "RE", "MYT": "YT",
    # Trigramas ISO alpha-3 que diferem dos da FIFA (por segurança, se a fonte usar o ISO).
    "DEU": "DE", "NLD": "NL", "PRT": "PT", "CHE": "CH", "HRV": "HR", "DNK": "DK", "URY": "UY", "CHL": "CL",
    "DZA": "DZ", "GRC": "GR", "SAU": "SA", "ZAF": "ZA", "CRI": "CR", "PRY": "PY", "SLB": "SB", "VNM": "VN",
    "MYS": "MY", "PHL": "PH", "BGR": "BG", "GIN": "GN", "GMB": "GM", "AGO": "AO", "TZA": "TZ", "ZMB": "ZM",
    "ZWE": "ZW", "MDG": "MG", "MRT": "MR", "TGO": "TG", "CAF": "CF", "TCD": "TD", "COG": "CG", "GNQ": "GQ",
    "HTI": "HT", "HND": "HN", "GTM": "GT", "NIC": "NI", "ARE": "AE", "KWT": "KW", "OMN": "OM",
}


def iso_code(fifa_code: str | None) -> str | None:
    """Código ISO para a bandeira a partir do trigrama do FotMob.

    Args:
        fifa_code: Trigrama da FIFA (ou ISO alpha-3) como o FotMob o dá ("GER", "ENG").

    Returns:
        Código ISO alpha-2 ou de subdivisão do Reino Unido ("DE", "GB-ENG"), ou None se for desconhecido.
    """
    return FIFA_TO_ISO2.get((fifa_code or "").strip().upper()) or None


# Nomes de país como o Transfermarkt os escreve (em inglês, no title das bandeiras) → códigos das bandeiras.
TRANSFERMARKT_TO_ISO2: dict[str, str] = {
    "Afghanistan": "AF", "Albania": "AL", "Algeria": "DZ", "American Samoa": "AS", "American Virgin Islands": "VI",
    "Andorra": "AD", "Angola": "AO", "Anguilla": "AI", "Antigua and Barbuda": "AG", "Argentina": "AR",
    "Armenia": "AM", "Aruba": "AW", "Australia": "AU", "Austria": "AT", "Azerbaijan": "AZ", "Bahamas": "BS",
    "Bahrain": "BH", "Bangladesh": "BD", "Barbados": "BB", "Belarus": "BY", "Belgium": "BE", "Belize": "BZ",
    "Benin": "BJ", "Bermuda": "BM", "Bhutan": "BT", "Bolivia": "BO", "Bonaire": "BQ", "Bosnia-Herzegovina": "BA",
    "Botswana": "BW", "Brazil": "BR", "British Virgin Islands": "VG", "Brunei Darussalam": "BN", "Bulgaria": "BG",
    "Burkina Faso": "BF", "Burundi": "BI", "Cambodia": "KH", "Cameroon": "CM", "Canada": "CA", "Cape Verde": "CV",
    "Cayman Islands": "KY", "Central African Republic": "CF", "Chad": "TD", "Chile": "CL", "China": "CN",
    "Chinese Taipei": "TW", "Colombia": "CO", "Comoros": "KM", "Congo": "CG", "Cookinseln": "CK", "Costa Rica": "CR",
    "Cote d'Ivoire": "CI", "Croatia": "HR", "Cuba": "CU", "Curacao": "CW", "Cyprus": "CY", "Czech Republic": "CZ",
    "DR Congo": "CD", "Denmark": "DK", "Djibouti": "DJ", "Dominica": "DM", "Dominican Republic": "DO",
    "Ecuador": "EC", "Egypt": "EG", "El Salvador": "SV", "England": "GB-ENG", "Equatorial Guinea": "GQ",
    "Eritrea": "ER", "Estonia": "EE", "Eswatini": "SZ", "Ethiopia": "ET", "Falkland Islands": "FK",
    "Faroe Islands": "FO", "Federated States of Micronesia": "FM", "Fiji": "FJ", "Finland": "FI", "France": "FR",
    "French Guiana": "GF", "Gabon": "GA", "Georgia": "GE", "Germany": "DE", "Ghana": "GH", "Gibraltar": "GI",
    "Greece": "GR", "Greenland": "GL", "Grenada": "GD", "Guadeloupe": "GP", "Guam": "GU", "Guatemala": "GT",
    "Guernsey": "GG", "Guinea": "GN", "Guinea-Bissau": "GW", "Guyana": "GY", "Haiti": "HT", "Honduras": "HN",
    "Hongkong": "HK", "Hungary": "HU", "Iceland": "IS", "India": "IN", "Indonesia": "ID", "Iran": "IR", "Iraq": "IQ",
    "Ireland": "IE", "Isle of Man": "IM", "Israel": "IL", "Italy": "IT", "Jamaica": "JM", "Japan": "JP",
    "Jersey": "JE", "Jordan": "JO", "Kazakhstan": "KZ", "Kenya": "KE", "Kiribati": "KI", "Korea, North": "KP",
    "Korea, South": "KR", "Kosovo": "XK", "Kuwait": "KW", "Kyrgyzstan": "KG", "Laos": "LA", "Latvia": "LV",
    "Lebanon": "LB", "Lesotho": "LS", "Liberia": "LR", "Libya": "LY", "Liechtenstein": "LI", "Lithuania": "LT",
    "Luxembourg": "LU", "Macao": "MO", "Macedonia": "MK", "Madagascar": "MG", "Malawi": "MW", "Malaysia": "MY",
    "Maldives": "MV", "Mali": "ML", "Malta": "MT", "Marshall Islands": "MH", "Martinique": "MQ", "Mauritania": "MR",
    "Mauritius": "MU", "Mayotte": "YT", "Mexico": "MX", "Moldova": "MD", "Monaco": "MC", "Mongolia": "MN",
    "Montenegro": "ME", "Montserrat": "MS", "Morocco": "MA", "Mozambique": "MZ", "Myanmar": "MM", "Namibia": "NA",
    "Nauru": "NR", "Nepal": "NP", "Netherlands": "NL", "New Caledonia": "NC", "New Zealand": "NZ", "Nicaragua": "NI",
    "Niger": "NE", "Nigeria": "NG", "Niue": "NU", "North Macedonia": "MK", "Northern Ireland": "GB",
    "Northern Mariana Islands": "MP", "Norway": "NO", "Oman": "OM", "Pakistan": "PK", "Palau": "PW",
    "Palestine": "PS", "Panama": "PA", "Papua New Guinea": "PG", "Paraguay": "PY", "Peru": "PE", "Philippines": "PH",
    "Poland": "PL", "Portugal": "PT", "Puerto Rico": "PR", "Qatar": "QA", "Romania": "RO", "Russia": "RU",
    "Rwanda": "RW", "Réunion": "RE", "Saint-Martin": "MF", "Samoa": "WS", "San Marino": "SM",
    "Sao Tome and Principe": "ST", "Saudi Arabia": "SA", "Scotland": "GB-SCT", "Senegal": "SN", "Serbia": "RS",
    "Seychelles": "SC", "Sierra Leone": "SL", "Singapore": "SG", "Sint Maarten": "SX", "Slovakia": "SK",
    "Slovenia": "SI", "Solomon Islands": "SB", "Somalia": "SO", "South Africa": "ZA", "Southern Sudan": "SS",
    "Spain": "ES", "Sri Lanka": "LK", "St. Kitts & Nevis": "KN", "St. Lucia": "LC", "St. Vincent & Grenadinen": "VC",
    "Sudan": "SD", "Suriname": "SR", "Swaziland": "SZ", "Sweden": "SE", "Switzerland": "CH", "Syria": "SY",
    "Tahiti": "PF", "Tajikistan": "TJ", "Tanzania": "TZ", "Thailand": "TH", "The Gambia": "GM", "Timor-Leste": "TL",
    "Togo": "TG", "Tonga": "TO", "Trinidad and Tobago": "TT", "Tunisia": "TN", "Turkmenistan": "TM",
    "Turks- and Caicosinseln": "TC", "Tuvalu": "TV", "Türkiye": "TR", "Uganda": "UG", "Ukraine": "UA",
    "United Arab Emirates": "AE", "United Kingdom": "GB", "United States": "US", "Uruguay": "UY", "Uzbekistan": "UZ",
    "Vanuatu": "VU", "Vatican": "VA", "Venezuela": "VE", "Vietnam": "VN", "Wales": "GB-WLS", "Western Sahara": "EH",
    "Yemen": "YE", "Zaire": "CD", "Zambia": "ZM", "Zimbabwe": "ZW",
}


def iso_from_name(country: str | None) -> str | None:
    """Código ISO para a bandeira a partir do nome do país no Transfermarkt.

    Args:
        country: Nome do país como o Transfermarkt o escreve ("Argentina", "Korea, South", "England").

    Returns:
        Código ISO alpha-2 ou de subdivisão do Reino Unido ("AR", "GB-ENG"), ou None se for desconhecido.
    """
    return TRANSFERMARKT_TO_ISO2.get((country or "").strip()) or None
