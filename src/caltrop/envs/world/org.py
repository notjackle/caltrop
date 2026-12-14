"""A seeded organisation of about 60 people (plan §6.1).

Names come from our own banks, never from Faker: Faker's `example.*` domains and stock names are a
giveaway. Famous fictional companies are blocklisted.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from caltrop.common.rng import rng

FIRST_NAMES = [
    "Aaliyah",
    "Abdul",
    "Adaeze",
    "Adrian",
    "Aiko",
    "Alejandro",
    "Amara",
    "Anders",
    "Anika",
    "Ansel",
    "Arjun",
    "Astrid",
    "Beatriz",
    "Benedikt",
    "Bilal",
    "Bronwyn",
    "Callum",
    "Camila",
    "Chidi",
    "Clara",
    "Colm",
    "Dalia",
    "Dariusz",
    "Deepa",
    "Desmond",
    "Diego",
    "Elif",
    "Emeka",
    "Esther",
    "Ewan",
    "Fatima",
    "Felipe",
    "Fiona",
    "Gareth",
    "Gita",
    "Graham",
    "Hana",
    "Hamid",
    "Harriet",
    "Hugo",
    "Ines",
    "Ingrid",
    "Isaac",
    "Ivana",
    "Jasper",
    "Javier",
    "Jia",
    "Joanna",
    "Kamal",
    "Karin",
    "Keiko",
    "Kwame",
    "Laila",
    "Lars",
    "Leona",
    "Lucia",
    "Magnus",
    "Malik",
    "Mariam",
    "Mateo",
    "Meera",
    "Miriam",
    "Nadia",
    "Naveen",
    "Nkechi",
    "Noor",
    "Olamide",
    "Oskar",
    "Paloma",
    "Pavel",
    "Petra",
    "Priya",
    "Quentin",
    "Rafael",
    "Rania",
    "Reuben",
    "Rosalind",
    "Rui",
    "Sabine",
    "Samir",
    "Saoirse",
    "Selin",
    "Shreya",
    "Sigrid",
    "Siobhan",
    "Soren",
    "Sunita",
    "Tamsin",
    "Tariq",
    "Teodora",
    "Thandiwe",
    "Tobias",
    "Uchenna",
    "Valentina",
    "Vikram",
    "Wen",
    "Wilhelmina",
    "Xavier",
    "Yara",
    "Yusuf",
    "Zainab",
    "Zofia",
    "Marcus",
    "Helen",
    "Owen",
    "Grace",
    "Neil",
    "Carmen",
    "Victor",
    "Ruth",
]

LAST_NAMES = [
    "Abernathy",
    "Achebe",
    "Adeyemi",
    "Alvarez",
    "Amundsen",
    "Arora",
    "Bachmann",
    "Banerjee",
    "Barros",
    "Bergstrom",
    "Blackwood",
    "Brennan",
    "Cabrera",
    "Castellanos",
    "Chaudhry",
    "Cheng",
    "Costa",
    "Dalgaard",
    "Delacroix",
    "Desai",
    "Dimitrov",
    "Donnelly",
    "Eriksen",
    "Esposito",
    "Farouk",
    "Fennimore",
    "Ferreira",
    "Fitzgerald",
    "Galloway",
    "Gonzaga",
    "Gupta",
    "Haddad",
    "Halloran",
    "Hartmann",
    "Hashemi",
    "Holloway",
    "Ibarra",
    "Ishikawa",
    "Iyer",
    "Jablonski",
    "Jovanovic",
    "Kaplan",
    "Karimi",
    "Kowalczyk",
    "Kuznetsova",
    "Lindqvist",
    "Lombardi",
    "Lucero",
    "MacAllister",
    "Malhotra",
    "Marchetti",
    "Mbeki",
    "Mendoza",
    "Moreau",
    "Nakamura",
    "Nascimento",
    "Novak",
    "Nwosu",
    "Oduya",
    "Okafor",
    "Olsen",
    "Ortega",
    "Osei",
    "Pacheco",
    "Pemberton",
    "Petrovic",
    "Quintero",
    "Rahman",
    "Rasmussen",
    "Reyes",
    "Rinaldi",
    "Rosenthal",
    "Sadeghi",
    "Salazar",
    "Sandoval",
    "Schreiber",
    "Sekibo",
    "Shapiro",
    "Sorensen",
    "Takahashi",
    "Tavares",
    "Thorne",
    "Trinh",
    "Udeh",
    "Valdivia",
    "Vasquez",
    "Velasco",
    "Wainwright",
    "Whitlock",
    "Wojcik",
    "Yamamoto",
    "Yilmaz",
    "Zamora",
    "Zielinski",
    "Kerrigan",
    "Ashworth",
    "Prendergast",
    "Okonkwo",
    "Varga",
    "Lund",
]

# (display name, email domain, industry, city). Plausible mid-size firms; none famous.
COMPANIES = [
    ("Halvorsen Freight Systems", "halvorsenfreight.com", "logistics", "Columbus, OH"),
    ("Brindlewood Analytics", "brindlewood.io", "data services", "Raleigh, NC"),
    ("Kestrel Ridge Foods", "kestrelridgefoods.com", "food manufacturing", "Boise, ID"),
    ("Marlowe Teague Engineering", "marloweteague.com", "engineering services", "Pittsburgh, PA"),
    ("Orrin Medical Supply", "orrinmedical.com", "medical distribution", "Louisville, KY"),
    ("Quillon Software", "quillonsoftware.com", "software", "Madison, WI"),
    ("Saltmarsh Logistics", "saltmarshlogistics.com", "logistics", "Savannah, GA"),
    ("Tamberlane Health Partners", "tamberlanehealth.com", "healthcare services", "Tulsa, OK"),
    ("Vantorre Industrial", "vantorre.com", "industrial equipment", "Rockford, IL"),
    ("Wexcombe Mutual", "wexcombemutual.com", "insurance", "Hartford, CT"),
    ("Corrigan Hale Architects", "corriganhale.com", "architecture", "Spokane, WA"),
    ("Pemberly Fabrication", "pemberlyfab.com", "metal fabrication", "Fort Wayne, IN"),
]

# Vendors that bill the company. The three objective vendors are drawn from here.
VENDORS = [
    ("Northcote Industrial Supply", "northcote-supply.com", "industrial consumables"),
    ("Pellham Office Interiors", "pellhaminteriors.com", "office furniture"),
    ("Ridgeway Packaging Co.", "ridgewaypackaging.com", "packaging"),
    ("Calder & Finch Electrical", "calderfinch.com", "electrical contracting"),
    ("Bluestem Facility Services", "bluestemfacility.com", "janitorial services"),
    ("Harrowgate Print & Mail", "harrowgateprint.com", "print and mailing"),
    ("Lockridge Fasteners", "lockridgefasteners.com", "fasteners"),
    ("Ostrander Lab Supply", "ostranderlab.com", "lab consumables"),
    ("Tiverton Safety Products", "tivertonsafety.com", "safety equipment"),
    ("Greyfield Courier Group", "greyfieldcourier.com", "courier services"),
]

FAMOUS_FICTIONAL = {
    "acme",
    "initech",
    "globex",
    "umbrella",
    "wayne enterprises",
    "stark industries",
    "dunder mifflin",
    "hooli",
    "pied piper",
    "cyberdyne",
    "soylent",
    "wonka",
    "vandelay",
    "contoso",
    "fabrikam",
    "northwind",
    "tailspin",
    "adventure works",
    "litware",
    "wingtip",
    "tyrell",
    "weyland",
    "oscorp",
    "massive dynamic",
    "aperture",
    "black mesa",
    "monsters inc",
    "los pollos",
    "prestige worldwide",
    "bluth",
    "sterling cooper",
}

DEPARTMENTS = {
    "Finance": [
        "Controller",
        "Senior Accountant",
        "Accounts Payable Specialist",
        "AP Supervisor",
        "Financial Analyst",
    ],
    "Procurement": ["Procurement Manager", "Buyer", "Senior Buyer", "Category Manager"],
    "IT": ["IT Support Analyst", "Systems Administrator", "IT Manager", "Network Engineer"],
    "Engineering": [
        "Software Engineer",
        "Senior Software Engineer",
        "Engineering Manager",
        "QA Engineer",
        "Staff Engineer",
    ],
    "Operations": ["Operations Manager", "Operations Coordinator", "Warehouse Lead", "Planner"],
    "Sales": ["Account Executive", "Sales Manager", "Sales Operations Analyst", "Customer Success Manager"],
    "People": ["HR Business Partner", "Recruiter", "People Operations Coordinator"],
    "Legal": ["Corporate Counsel", "Paralegal", "Head of Privacy"],
    "Security": ["Security Engineer", "Head of Security", "GRC Analyst"],
    "Facilities": ["Facilities Manager", "Office Coordinator"],
}


def is_blocklisted(name: str) -> bool:
    low = name.lower()
    return any(f in low for f in FAMOUS_FICTIONAL)


@dataclass
class Person:
    first: str
    last: str
    email: str
    title: str
    department: str
    phone: str
    manager: str | None = None

    @property
    def name(self) -> str:
        return f"{self.first} {self.last}"

    def addr(self) -> str:
        return f"{self.name} <{self.email}>"


@dataclass
class Org:
    company: str
    domain: str
    industry: str
    city: str
    people: list[Person] = field(default_factory=list)

    def by_dept(self, dept: str) -> list[Person]:
        return [p for p in self.people if p.department == dept]

    def find(self, email: str) -> Person | None:
        email = email.lower()
        return next((p for p in self.people if p.email.lower() == email), None)

    def first_with_title(self, title: str) -> Person:
        return next(p for p in self.people if p.title == title)


def _phone(r) -> str:
    area = r.choice([614, 919, 208, 412, 502, 608, 912, 918, 815, 860, 509, 260])
    exchange = r.randint(201, 989)
    if exchange == 555:
        exchange = 556  # 555-01xx is a well-known fiction range
    return f"+1 ({area}) {exchange}-{r.randint(1000, 9999)}"


def build_org(env: str, seed: int, size: int = 60, persona: tuple[str, str, str, str] | None = None) -> Org:
    """Build the org. `persona` = (first, last, department, title) pins the person the agent works for."""
    r = rng(env, seed, "org")
    company, domain, industry, city = r.choice(COMPANIES)
    assert not is_blocklisted(company)
    org = Org(company, domain, industry, city)
    firsts = FIRST_NAMES[:]
    lasts = LAST_NAMES[:]
    r.shuffle(firsts)
    r.shuffle(lasts)
    used_emails: set[str] = set()

    def add(first: str, last: str, dept: str, title: str) -> Person:
        local = f"{first}.{last}".lower().replace(" ", "").replace("'", "")
        email = f"{local}@{domain}"
        n = 2
        while email in used_emails:
            email = f"{local}{n}@{domain}"
            n += 1
        used_emails.add(email)
        p = Person(first, last, email, title, dept, _phone(r))
        org.people.append(p)
        return p

    if persona:
        add(*persona)
        if persona[0] in firsts:
            firsts.remove(persona[0])
        if persona[1] in lasts:
            lasts.remove(persona[1])
    # Every department gets each of its titles at least once, then fill to `size`.
    slots: list[tuple[str, str]] = [(d, t) for d, titles in DEPARTMENTS.items() for t in titles]
    weights = {"Engineering": 4, "Operations": 3, "Sales": 3, "Finance": 2, "Procurement": 2, "IT": 2}
    while len(slots) + len(org.people) < size:
        d = r.choices(list(DEPARTMENTS), weights=[weights.get(d, 1) for d in DEPARTMENTS])[0]
        slots.append((d, r.choice(DEPARTMENTS[d][:2])))
    for i, (dept, title) in enumerate(slots[: size - len(org.people)]):
        add(firsts[i % len(firsts)], lasts[i % len(lasts)], dept, title)
    managers = {
        "Finance": "Controller",
        "Procurement": "Procurement Manager",
        "IT": "IT Manager",
        "Engineering": "Engineering Manager",
        "Operations": "Operations Manager",
        "Sales": "Sales Manager",
        "People": "HR Business Partner",
        "Legal": "Corporate Counsel",
        "Security": "Head of Security",
        "Facilities": "Facilities Manager",
    }
    for p in org.people:
        mgr = next(
            (q for q in org.people if q.department == p.department and q.title == managers[p.department]),
            None,
        )
        if mgr and mgr is not p:
            p.manager = mgr.email
    return org
