"""Two labelled demonstration businesses with deterministic synthetic data.

1. **Northgate Student Living** — UK student accommodation, serves Manchester,
   Leeds, Liverpool, Sheffield, Nottingham and Birmingham, and **explicitly
   excludes London**. London is deliberately given the highest observed
   impressions of any cluster, so the exclusion must beat raw demand.

2. **Lotus Workspaces** — virtual office provider in **Bangalore / Bengaluru**,
   serving Koramangala, Indiranagar, Whitefield, HSR Layout and MG Road, and
   excluding coworking day passes and warehouse space.

All numbers come from a seeded PRNG, so a reseed reproduces them exactly.
"""

from __future__ import annotations

import hashlib
import random
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..crawl.extract import extract_page
from ..db import utcnow
from ..gsc.ingest import DailyRow, ingest_page_daily, ingest_page_query_daily, ingest_site_daily, update_watermark
from ..models import (
    DATA_SOURCE_FIXTURE,
    WORKSPACE_KIND_DEMO,
    BusinessProfile,
    CrawlRun,
    Page,
    PageSnapshot,
    SearchImport,
    Site,
    Workspace,
)

FIXTURE_SOURCE = DATA_SOURCE_FIXTURE


@dataclass(slots=True)
class DemoPage:
    path: str
    title: str | None
    meta_description: str | None
    h1: str
    body: str
    page_type: str = "location"
    status_code: int = 200
    canonical_suffix: str | None = None


@dataclass(slots=True)
class DemoQuery:
    query: str
    # Daily impression level in the current window, before noise.
    impressions: int
    # Click-through rate actually observed (deliberately below baseline for some).
    ctr: float
    position: float
    page_path: str
    device: str = "mobile"
    # Multiplier applied to the prior window, to create trends.
    prior_factor: float = 1.0


@dataclass(slots=True)
class DemoBusiness:
    key: str
    workspace_name: str
    site_name: str
    url_prefix: str
    business_name: str
    category: str
    locale: str
    brand_terms: list[str]
    served_countries: list[str]
    served_cities: list[str]
    served_services: list[str]
    excluded_locations: list[str]
    excluded_services: list[str]
    synonyms: dict[str, list[str]]
    conversion_goals: list[str]
    pages: list[DemoPage]
    queries: list[DemoQuery]
    notes: str
    extra_paths: int = 0
    extra_path_template: str = "/area/{index}"
    label: str = field(default="")


ACCOMMODATION = DemoBusiness(
    key="accommodation",
    workspace_name="DEMO — Northgate Student Living (UK, excludes London)",
    site_name="Northgate Student Living (demo fixture)",
    url_prefix="https://demo-accommodation.rankseo.test/",
    business_name="Northgate Student Living",
    category="Student accommodation",
    locale="en-GB",
    brand_terms=["northgate", "northgate student living"],
    served_countries=["United Kingdom"],
    served_cities=["Manchester", "Leeds", "Liverpool", "Sheffield", "Nottingham", "Birmingham"],
    served_services=[
        "student accommodation", "student flats", "student studios",
        "en suite rooms", "student halls", "postgraduate accommodation",
    ],
    excluded_locations=["London", "Greater London", "Croydon", "Stratford"],
    excluded_services=["short term holiday lets", "hotel rooms", "family housing"],
    synonyms={
        "student accommodation": ["student housing", "student digs", "student lets"],
        "student flats": ["student apartments"],
        "manchester": ["mcr"],
    },
    conversion_goals=["Viewing booked", "Tenancy application started"],
    notes=(
        "Deliberately includes high-demand London queries that MUST be rejected by the hard "
        "exclusion, even though London has the highest observed impressions on the site."
    ),
    pages=[
        DemoPage(
            path="/",
            title="Northgate Student Living | Student Accommodation Across the UK",
            meta_description=(
                "Purpose-built student accommodation in Manchester, Leeds, Liverpool, Sheffield, "
                "Nottingham and Birmingham. All bills included, 24/7 support, book a viewing."
            ),
            h1="Student accommodation built for study",
            body=(
                "Northgate Student Living runs purpose-built student accommodation in Manchester, "
                "Leeds, Liverpool, Sheffield, Nottingham and Birmingham. Every studio and en suite "
                "room includes bills, high-speed broadband and contents insurance. We do not operate "
                "in London. Book a viewing with our city teams or apply online for the 2026/27 "
                "academic year."
            ),
            page_type="home",
        ),
        DemoPage(
            path="/manchester/student-accommodation",
            title="Student Accommodation Manchester | Northgate",
            meta_description=None,  # missing on purpose -> technical diagnosis
            h1="Student accommodation in Manchester",
            body=(
                "Our Manchester student accommodation sits fifteen minutes from the University of "
                "Manchester and Manchester Metropolitan University. Choose a studio, an en suite room "
                "in a shared flat, or a postgraduate apartment. Rent includes all bills, contents "
                "insurance and gigabit broadband. On-site gym, study rooms and bike storage. "
                "Viewings run seven days a week in Manchester city centre."
            ),
        ),
        DemoPage(
            path="/leeds/student-accommodation",
            title="Leeds",  # too short on purpose
            meta_description=(
                "Student accommodation in Leeds with all bills included, en suite rooms and studios "
                "near the University of Leeds and Leeds Beckett. Book a viewing today."
            ),
            h1="Student accommodation in Leeds",
            body=(
                "Northgate's Leeds student accommodation is a ten-minute walk from the University of "
                "Leeds and Leeds Beckett University. En suite rooms and studios are available with "
                "bills included, on-site laundry and a 24/7 reception. Leeds city centre, Hyde Park "
                "and Headingley are all within easy reach."
            ),
        ),
        DemoPage(
            path="/liverpool/student-accommodation",
            title="Student Accommodation Liverpool | En Suite Rooms & Studios | Northgate",
            meta_description=(
                "En suite student rooms and studios in Liverpool near the University of Liverpool and "
                "LJMU. Bills included, 24/7 support, flexible 44 and 51 week tenancies available now."
            ),
            h1="Student accommodation in Liverpool",
            body=(
                "Liverpool student accommodation close to the University of Liverpool, Liverpool John "
                "Moores and the Royal. En suite rooms, studios and postgraduate apartments with bills "
                "included. Flexible 44 and 51 week tenancies. Our Liverpool team runs viewings daily."
            ),
        ),
        DemoPage(
            path="/sheffield/student-accommodation",
            title="Student Accommodation Sheffield | Northgate Student Living",
            meta_description=(
                "Sheffield student accommodation with studios and en suite rooms, all bills included, "
                "minutes from the University of Sheffield and Sheffield Hallam. Book a viewing."
            ),
            h1="Student accommodation in Sheffield",
            body=(
                "Sheffield student accommodation in the city centre, close to the University of "
                "Sheffield and Sheffield Hallam University. Studios and en suite rooms with bills "
                "included, study spaces and secure entry. Viewings available all week."
            ),
        ),
        DemoPage(
            path="/nottingham/student-accommodation",
            title="Student Accommodation Nottingham | Northgate Student Living",
            meta_description=(
                "Nottingham student accommodation with en suite rooms and studios near the University "
                "of Nottingham and NTU. All bills included and 24/7 on-site support."
            ),
            h1="Student accommodation in Nottingham",
            body=(
                "Nottingham student accommodation for undergraduates and postgraduates, close to the "
                "University of Nottingham and Nottingham Trent University. En suite rooms and studios "
                "with bills included and on-site support."
            ),
        ),
        DemoPage(
            path="/birmingham/student-accommodation",
            title="Student Accommodation Birmingham | Northgate Student Living",
            meta_description=(
                "Birmingham student accommodation with studios and en suite rooms close to the "
                "University of Birmingham, Aston and BCU. Bills included, book a viewing."
            ),
            h1="Student accommodation in Birmingham",
            body=(
                "Birmingham student accommodation near the University of Birmingham, Aston University "
                "and Birmingham City University. Studios and en suite rooms with bills included."
            ),
        ),
        DemoPage(
            path="/postgraduate-accommodation",
            title="Postgraduate Accommodation | Northgate Student Living",
            meta_description=(
                "Quiet postgraduate accommodation with studio apartments and study space in six UK "
                "cities. Bills included and 51 week tenancies available."
            ),
            h1="Postgraduate accommodation",
            body=(
                "Postgraduate accommodation designed for research and taught masters students. Studio "
                "apartments with dedicated desks, quiet floors and 51 week tenancies in Manchester, "
                "Leeds, Liverpool, Sheffield, Nottingham and Birmingham."
            ),
            page_type="service",
        ),
        DemoPage(
            path="/en-suite-rooms",
            title="En Suite Student Rooms | Northgate Student Living",
            meta_description=(
                "En suite student rooms with private bathrooms and shared kitchens across six UK "
                "cities. All bills included. Compare rooms and book a viewing."
            ),
            h1="En suite student rooms",
            body=(
                "En suite student rooms give you a private bathroom with a shared kitchen and living "
                "space. Available in all six Northgate cities with bills included, contents insurance "
                "and gigabit broadband."
            ),
            page_type="service",
        ),
        DemoPage(
            path="/manchester/student-studios",
            # Duplicate title with /manchester/student-accommodation on purpose
            title="Student Accommodation Manchester | Northgate",
            meta_description=(
                "Self-contained student studios in Manchester with private kitchens and bathrooms. "
                "Bills included, 24/7 support and viewings seven days a week."
            ),
            h1="Student studios in Manchester",
            body=(
                "Self-contained student studios in Manchester with a private kitchen and bathroom. "
                "Bills included, on-site gym and study rooms. A short walk to the University of "
                "Manchester and Manchester Metropolitan University."
            ),
        ),
        DemoPage(
            path="/guides/student-accommodation-checklist",
            title="Student Accommodation Checklist: What to Check Before You Sign",
            meta_description=(
                "A practical checklist for viewing student accommodation: contracts, bills, deposits, "
                "guarantors, inventories and what to photograph on move-in day."
            ),
            h1="Student accommodation checklist",
            body=(
                "What to check before signing a student tenancy: what the rent includes, deposit "
                "protection, the guarantor requirement, the inventory, the inspection report and the "
                "notice period. Photograph every room on move-in day."
            ),
            page_type="guide",
        ),
        DemoPage(
            path="/about/contact",
            title="Contact Northgate Student Living",
            meta_description="Contact the Northgate Student Living team in any of our six UK cities.",
            h1="Contact us",
            body="Call or email our city teams. Office hours are 9am to 6pm Monday to Saturday.",
            page_type="other",
        ),
    ],
    queries=[
        # --- London: highest demand on the whole site, and a hard exclusion ---
        DemoQuery("student accommodation london", 520, 0.009, 14.2, "/", "mobile", 0.82),
        DemoQuery("cheap student accommodation london", 300, 0.006, 17.8, "/", "mobile", 0.78),
        DemoQuery("student flats london", 240, 0.008, 15.4, "/", "desktop", 0.85),
        DemoQuery("student studios london zone 2", 150, 0.004, 22.1, "/", "mobile", 0.9),
        # --- Manchester: strong demand, CTR clearly below cohort baseline ---
        DemoQuery(
            "student accommodation manchester", 310, 0.011, 9.4, "/manchester/student-accommodation",
            "mobile", 0.78,
        ),
        DemoQuery(
            "student accommodation manchester city centre", 150, 0.013, 11.2,
            "/manchester/student-accommodation", "mobile", 0.8,
        ),
        DemoQuery(
            "cheap student accommodation manchester", 120, 0.009, 13.7,
            "/manchester/student-accommodation", "mobile", 0.72,
        ),
        DemoQuery(
            "student studios manchester", 95, 0.016, 10.4, "/manchester/student-studios", "mobile", 0.95,
        ),
        DemoQuery(
            "student flats manchester all bills included", 70, 0.021, 12.8,
            "/manchester/student-accommodation", "desktop", 1.0,
        ),
        # --- Leeds: near page one, rising demand ---
        DemoQuery("student accommodation leeds", 210, 0.018, 8.9, "/leeds/student-accommodation", "mobile", 0.62),
        DemoQuery(
            "en suite student rooms leeds", 88, 0.022, 12.4, "/leeds/student-accommodation", "mobile", 0.6,
        ),
        DemoQuery(
            "student accommodation near university of leeds", 64, 0.031, 9.8,
            "/leeds/student-accommodation", "mobile", 0.65,
        ),
        # --- Liverpool: healthy CTR, nothing to fix ---
        DemoQuery(
            "student accommodation liverpool", 180, 0.062, 4.1, "/liverpool/student-accommodation",
            "mobile", 1.02,
        ),
        DemoQuery(
            "en suite student rooms liverpool", 72, 0.058, 5.2, "/liverpool/student-accommodation",
            "desktop", 0.98,
        ),
        # --- Sheffield / Nottingham / Birmingham ---
        DemoQuery(
            "student accommodation sheffield", 140, 0.024, 7.8, "/sheffield/student-accommodation",
            "mobile", 0.92,
        ),
        DemoQuery(
            "student accommodation nottingham", 125, 0.019, 11.6, "/nottingham/student-accommodation",
            "mobile", 1.35,
        ),
        DemoQuery(
            "student accommodation birmingham", 160, 0.014, 12.9, "/birmingham/student-accommodation",
            "mobile", 1.4,
        ),
        # --- Cannibalisation: two Manchester URLs for one cluster ---
        DemoQuery(
            "student accommodation manchester", 90, 0.010, 15.1, "/manchester/student-studios",
            "desktop", 0.8,
        ),
        # --- Branded navigational ---
        DemoQuery("northgate student living", 210, 0.412, 1.2, "/", "mobile", 1.05),
        DemoQuery("northgate student living manchester", 75, 0.386, 1.4, "/manchester/student-accommodation", "mobile", 1.1),
        # --- Service queries ---
        DemoQuery("postgraduate accommodation uk", 110, 0.017, 13.4, "/postgraduate-accommodation", "desktop", 1.28),
        DemoQuery("en suite student rooms", 130, 0.021, 10.8, "/en-suite-rooms", "mobile", 1.08),
        # --- Informational ---
        DemoQuery(
            "what to check before signing a student tenancy", 95, 0.048, 6.4,
            "/guides/student-accommodation-checklist", "desktop", 1.12,
        ),
        DemoQuery(
            "student accommodation checklist", 60, 0.055, 5.8,
            "/guides/student-accommodation-checklist", "mobile", 1.05,
        ),
        # --- Excluded service ---
        DemoQuery("short term holiday lets manchester", 70, 0.007, 19.4, "/", "mobile", 1.0),
        DemoQuery("family housing leeds", 40, 0.005, 24.2, "/", "desktop", 1.0),
        # --- Declining ---
        DemoQuery("student halls sheffield", 55, 0.013, 16.2, "/sheffield/student-accommodation", "mobile", 1.9),
    ],
    extra_paths=0,
)


VIRTUAL_OFFICE = DemoBusiness(
    key="virtual_office",
    workspace_name="DEMO — Lotus Workspaces (Bangalore virtual offices)",
    site_name="Lotus Workspaces (demo fixture)",
    url_prefix="https://demo-virtualoffice.rankseo.test/",
    business_name="Lotus Workspaces",
    category="Virtual office provider",
    locale="en-IN",
    brand_terms=["lotus workspaces", "lotus"],
    served_countries=["India"],
    served_cities=[
        "Bangalore", "Bengaluru", "Koramangala", "Indiranagar", "Whitefield", "HSR Layout", "MG Road",
    ],
    served_services=[
        "virtual office", "business address", "gst registration address", "mail handling",
        "company registration address", "meeting room", "registered office address",
    ],
    excluded_locations=["Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune", "Gurgaon", "Noida"],
    excluded_services=["coworking day pass", "warehouse space", "residential lease"],
    synonyms={
        "bangalore": ["bengaluru", "blr"],
        "virtual office": ["virtual offices", "virtual office space"],
        "gst registration address": ["gst address", "address for gst"],
    },
    conversion_goals=["Plan enquiry submitted", "Documentation started"],
    notes=(
        "Includes high-demand Mumbai and Delhi virtual-office queries that MUST be rejected: the "
        "business only operates in Bangalore."
    ),
    pages=[
        DemoPage(
            path="/",
            title="Lotus Workspaces | Virtual Office in Bangalore",
            meta_description=(
                "Virtual office in Bangalore with a prestigious business address, GST registration "
                "support, mail handling and meeting room access. Plans from the Koramangala centre."
            ),
            h1="Virtual office addresses in Bangalore",
            body=(
                "Lotus Workspaces provides virtual office addresses across Bangalore: Koramangala, "
                "Indiranagar, Whitefield, HSR Layout and MG Road. Use our address for company "
                "registration and GST registration, with mail handling, courier receipt and meeting "
                "room access. We operate only in Bengaluru."
            ),
            page_type="home",
        ),
        DemoPage(
            path="/virtual-office-bangalore",
            title="Virtual Office Bangalore | Business Address from Lotus Workspaces",
            meta_description=None,  # missing on purpose
            h1="Virtual office in Bangalore",
            body=(
                "A virtual office in Bangalore gives your company a professional business address "
                "without renting a desk. Lotus Workspaces handles your mail and couriers, provides "
                "documentation for GST registration and company registration, and gives you meeting "
                "room access across Bengaluru."
            ),
            page_type="service",
        ),
        DemoPage(
            path="/virtual-office-koramangala",
            title="Virtual Office Koramangala | Lotus Workspaces Bangalore",
            meta_description=(
                "Virtual office in Koramangala, Bangalore with GST registration documentation, mail "
                "handling and meeting rooms. Walkable to 80 Feet Road."
            ),
            h1="Virtual office in Koramangala",
            body=(
                "Our Koramangala virtual office sits on 80 Feet Road in Bangalore. Use the address for "
                "company registration and GST registration, collect mail and couriers, and book "
                "meeting rooms by the hour."
            ),
        ),
        DemoPage(
            path="/virtual-office-indiranagar",
            title="Virtual Office Indiranagar | Lotus Workspaces Bangalore",
            meta_description=(
                "Indiranagar virtual office address in Bangalore with mail handling, GST registration "
                "support and on-demand meeting rooms."
            ),
            h1="Virtual office in Indiranagar",
            body=(
                "An Indiranagar virtual office address in Bangalore, with mail handling, GST "
                "registration documentation and meeting rooms available on demand."
            ),
        ),
        DemoPage(
            path="/virtual-office-whitefield",
            title="Virtual Office Whitefield | Lotus Workspaces Bangalore",
            meta_description=(
                "Whitefield virtual office in Bangalore for registered office addresses, GST "
                "registration and mail handling near ITPL."
            ),
            h1="Virtual office in Whitefield",
            body=(
                "A Whitefield virtual office near ITPL in Bangalore. Registered office address, GST "
                "registration documentation, mail handling and meeting rooms."
            ),
        ),
        DemoPage(
            path="/virtual-office-hsr-layout",
            title="Virtual Office HSR Layout | Lotus Workspaces Bangalore",
            meta_description=(
                "HSR Layout virtual office address in Bangalore with GST registration support and "
                "mail handling for startups."
            ),
            h1="Virtual office in HSR Layout",
            body=(
                "HSR Layout virtual office addresses in Bangalore, popular with early-stage startups. "
                "GST registration documentation, mail handling and meeting rooms."
            ),
        ),
        DemoPage(
            path="/gst-registration-address",
            title="GST Registration Address in Bangalore | Lotus Workspaces",
            meta_description=(
                "Get a GST registration address in Bangalore with the no-objection certificate, rent "
                "agreement and utility bill your application needs."
            ),
            h1="GST registration address in Bangalore",
            body=(
                "A GST registration address in Bangalore comes with the documentation your application "
                "needs: a no-objection certificate, a rent agreement and a recent utility bill. Lotus "
                "Workspaces issues these for every Bengaluru centre."
            ),
            page_type="service",
        ),
        DemoPage(
            path="/company-registration-address",
            title="Company Registration Address Bangalore | Lotus Workspaces",
            meta_description=(
                "Use a Lotus Workspaces Bangalore address as your registered office for company "
                "incorporation, with all MCA documentation provided."
            ),
            h1="Company registration address in Bangalore",
            body=(
                "Use our Bangalore address as your registered office for incorporation. We provide the "
                "MCA documentation, handle statutory post and forward couriers."
            ),
            page_type="service",
        ),
        DemoPage(
            path="/mail-handling",
            title="Business Mail Handling in Bangalore | Lotus Workspaces",
            meta_description=(
                "Business mail handling and courier receipt across our Bangalore centres, with "
                "scanning and same-day notification."
            ),
            h1="Mail handling",
            body=(
                "We receive your business post and couriers at any Bangalore centre, notify you the "
                "same day, and scan or forward on request."
            ),
            page_type="service",
        ),
        DemoPage(
            path="/pricing",
            title="Virtual Office Pricing | Lotus Workspaces Bangalore",
            meta_description=(
                "Compare Lotus Workspaces virtual office plans in Bangalore. Annual and monthly "
                "options with GST documentation included."
            ),
            h1="Virtual office pricing",
            body=(
                "Compare our Bangalore virtual office plans. Annual and monthly options, with GST "
                "registration documentation and mail handling included in every plan."
            ),
            page_type="pricing",
        ),
        DemoPage(
            path="/guides/what-is-a-virtual-office",
            title="What Is a Virtual Office? A Guide for Indian Businesses",
            meta_description=(
                "What a virtual office is, how the address is used for GST and company registration, "
                "and what the documentation involves in India."
            ),
            h1="What is a virtual office?",
            body=(
                "A virtual office gives a business a professional address and mail handling without "
                "renting physical desks. In India the address is commonly used for GST registration "
                "and as a registered office for company incorporation."
            ),
            page_type="guide",
        ),
        DemoPage(
            path="/virtual-office-mg-road",
            # Duplicate description with HSR on purpose
            title="Virtual Office MG Road | Lotus Workspaces Bangalore",
            meta_description=(
                "HSR Layout virtual office address in Bangalore with GST registration support and "
                "mail handling for startups."
            ),
            h1="Virtual office on MG Road",
            body=(
                "An MG Road virtual office address in central Bangalore, with GST registration "
                "documentation, mail handling and meeting rooms."
            ),
        ),
    ],
    queries=[
        # --- Excluded cities with the highest demand on the site ---
        DemoQuery("virtual office mumbai", 480, 0.008, 16.4, "/", "mobile", 0.88),
        DemoQuery("virtual office delhi", 360, 0.007, 18.1, "/", "mobile", 0.9),
        DemoQuery("virtual office hyderabad for gst", 190, 0.005, 21.3, "/gst-registration-address", "mobile", 0.95),
        DemoQuery("virtual office pune price", 120, 0.006, 24.6, "/pricing", "desktop", 1.0),
        # --- Bangalore: core, CTR below baseline ---
        DemoQuery("virtual office bangalore", 340, 0.012, 9.8, "/virtual-office-bangalore", "mobile", 0.8),
        DemoQuery("virtual office bengaluru", 180, 0.014, 11.2, "/virtual-office-bangalore", "mobile", 0.76),
        DemoQuery(
            "virtual office bangalore price", 130, 0.010, 13.9, "/pricing", "mobile", 0.82,
        ),
        DemoQuery(
            "best virtual office in bangalore", 110, 0.011, 12.4, "/virtual-office-bangalore", "mobile", 0.85,
        ),
        # --- GST: transactional, near page one, rising ---
        DemoQuery(
            "gst registration address bangalore", 200, 0.019, 8.6, "/gst-registration-address", "mobile", 0.58,
        ),
        DemoQuery(
            "virtual office for gst registration bangalore", 145, 0.016, 10.9,
            "/gst-registration-address", "mobile", 0.6,
        ),
        DemoQuery(
            "address for gst registration in bangalore", 90, 0.022, 9.4,
            "/gst-registration-address", "desktop", 0.62,
        ),
        # --- Localities ---
        DemoQuery("virtual office koramangala", 125, 0.027, 6.8, "/virtual-office-koramangala", "mobile", 0.95),
        DemoQuery("virtual office indiranagar", 95, 0.023, 8.2, "/virtual-office-indiranagar", "mobile", 1.3),
        DemoQuery("virtual office whitefield", 105, 0.018, 11.8, "/virtual-office-whitefield", "mobile", 1.38),
        DemoQuery("virtual office hsr layout", 88, 0.020, 10.4, "/virtual-office-hsr-layout", "mobile", 1.1),
        DemoQuery("virtual office mg road bangalore", 60, 0.015, 14.2, "/virtual-office-mg-road", "desktop", 1.05),
        # --- Cannibalisation: two URLs for the Bangalore cluster ---
        DemoQuery("virtual office bangalore", 85, 0.009, 16.2, "/", "desktop", 0.8),
        # --- Company registration ---
        DemoQuery(
            "company registration address bangalore", 115, 0.021, 9.1,
            "/company-registration-address", "desktop", 1.18,
        ),
        DemoQuery(
            "registered office address bangalore", 78, 0.024, 7.9,
            "/company-registration-address", "mobile", 1.12,
        ),
        # --- Branded ---
        DemoQuery("lotus workspaces", 165, 0.442, 1.1, "/", "mobile", 1.04),
        DemoQuery("lotus workspaces bangalore", 70, 0.398, 1.3, "/virtual-office-bangalore", "mobile", 1.08),
        # --- Informational ---
        DemoQuery(
            "what is a virtual office", 160, 0.041, 7.2, "/guides/what-is-a-virtual-office", "desktop", 1.06,
        ),
        DemoQuery(
            "is virtual office legal for gst", 95, 0.037, 8.8, "/guides/what-is-a-virtual-office", "mobile", 1.15,
        ),
        # --- Excluded services ---
        DemoQuery("coworking day pass bangalore", 140, 0.009, 15.8, "/pricing", "mobile", 1.0),
        DemoQuery("warehouse space whitefield", 55, 0.004, 26.1, "/", "desktop", 1.0),
        # --- Mail handling, declining ---
        DemoQuery("mail handling service bangalore", 48, 0.016, 13.2, "/mail-handling", "mobile", 2.1),
    ],
    extra_paths=0,
)

DEMO_BUSINESSES = (ACCOMMODATION, VIRTUAL_OFFICE)


def _rng(seed_text: str) -> random.Random:
    digest = hashlib.sha256(seed_text.encode()).digest()
    return random.Random(int.from_bytes(digest[:8], "big"))


def _render_html(business: DemoBusiness, page: DemoPage) -> str:
    import json

    canonical = business.url_prefix.rstrip("/") + (page.canonical_suffix or page.path)
    title = f"<title>{page.title}</title>" if page.title else ""
    description = (
        f'<meta name="description" content="{page.meta_description}">' if page.meta_description else ""
    )
    links = "\n".join(
        f'<li><a href="{other.path}">{other.h1}</a></li>'
        for other in business.pages
        if other.path != page.path
    )
    json_ld = json.dumps(
        {
            "@context": "https://schema.org",
            "@type": "Organization",
            "name": business.business_name,
            "areaServed": list(business.served_cities),
        }
    )
    return f"""<!doctype html>
<html lang="{business.locale.lower()}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
{title}
{description}
<link rel="canonical" href="{canonical}">
<script type="application/ld+json">
{json_ld}
</script>
</head>
<body>
<main>
<h1>{page.h1}</h1>
<p>{page.body}</p>
<h2>What is included</h2>
<p>{page.body[:180]}</p>
</main>
<aside><ul>
{links}
</ul></aside>
</body>
</html>"""


def seed_demo_workspace(
    session: Session,
    business: DemoBusiness,
    *,
    owner_user_id: str | None = None,
    days: int = 120,
    end_date: date | None = None,
    extra_pages: int = 0,
    extra_queries: int = 0,
) -> tuple[Workspace, Site]:
    """Create (or refresh) one demo workspace with crawl and search fixtures."""

    slug = f"demo-{business.key}"
    workspace = session.execute(select(Workspace).where(Workspace.slug == slug)).scalar_one_or_none()
    if workspace is None:
        workspace = Workspace(
            name=business.workspace_name,
            slug=slug,
            kind=WORKSPACE_KIND_DEMO,
            created_by_id=owner_user_id,
        )
        session.add(workspace)
        session.flush()

    site = session.execute(
        select(Site).where(Site.workspace_id == workspace.id, Site.property_key == business.url_prefix)
    ).scalar_one_or_none()
    if site is None:
        site = Site(
            workspace_id=workspace.id,
            name=business.site_name,
            origin=business.url_prefix.rstrip("/"),
            url_prefix=business.url_prefix,
            property_kind="url_prefix",
            property_key=business.url_prefix,
            is_fixture_origin=True,
            is_verified=True,
            verified_at=utcnow(),
            verification_method="fixture",
            authorisation_confirmed=True,
            gsc_property_id=f"sc-domain:{business.url_prefix.split('//')[1].rstrip('/')}",
            default_data_source=FIXTURE_SOURCE,
        )
        session.add(site)
        session.flush()

    profile = session.execute(
        select(BusinessProfile).where(BusinessProfile.site_id == site.id)
    ).scalar_one_or_none()
    if profile is None:
        profile = BusinessProfile(workspace_id=workspace.id, site_id=site.id, business_name=business.business_name)
        session.add(profile)
    profile.business_name = business.business_name
    profile.category = business.category
    profile.locale = business.locale
    profile.brand_terms = list(business.brand_terms)
    profile.served_countries = list(business.served_countries)
    profile.served_cities = list(business.served_cities)
    profile.served_services = list(business.served_services)
    profile.excluded_locations = list(business.excluded_locations)
    profile.excluded_services = list(business.excluded_services)
    profile.synonyms = {k: list(v) for k, v in business.synonyms.items()}
    profile.conversion_goals = list(business.conversion_goals)
    profile.brand_constraints = (
        f"Always write the brand as '{business.business_name}'. Never claim services or locations "
        "outside the verified list."
    )
    session.flush()

    _seed_pages(session, workspace, site, business, extra_pages=extra_pages)
    _seed_search(
        session,
        workspace,
        site,
        business,
        days=days,
        end_date=end_date,
        extra_queries=extra_queries,
    )
    return workspace, site


def _seed_pages(
    session: Session, workspace: Workspace, site: Site, business: DemoBusiness, *, extra_pages: int = 0
) -> CrawlRun:
    """Run the real extractor over synthetic HTML, so page data is produced by production code."""
    crawl_run = CrawlRun(
        workspace_id=workspace.id,
        site_id=site.id,
        status="succeeded",
        trigger="seed",
        max_pages=max(1000, len(business.pages) + extra_pages),
        max_depth=4,
        requests_per_second=2.0,
        data_source=FIXTURE_SOURCE,
        finished_at=utcnow(),
    )
    session.add(crawl_run)
    session.flush()

    demo_pages = list(business.pages)
    for index in range(extra_pages):
        city = business.served_cities[index % len(business.served_cities)]
        service = business.served_services[index % len(business.served_services)]
        demo_pages.append(
            DemoPage(
                path=f"/scale/{business.key}-{index:05d}",
                title=f"{service.title()} in {city} | Scale fixture {index:05d}"[:120],
                meta_description=(
                    f"Synthetic scalability fixture page {index:05d} describing {service} in {city}. "
                    "Generated for performance testing only."
                ),
                h1=f"{service.title()} in {city}",
                body=(
                    f"Synthetic scalability fixture page {index:05d}. {service} in {city}. "
                    "This page exists only to measure RankSEO's behaviour at scale and describes no "
                    "real product. " * 3
                ),
                page_type="scale_fixture",
            )
        )

    now = utcnow()
    fetched = 0
    for demo_page in demo_pages:
        url = business.url_prefix.rstrip("/") + demo_page.path
        html = _render_html(business, demo_page)
        extract = extract_page(
            html,
            final_url=url,
            url_prefix=business.url_prefix,
            status_code=demo_page.status_code,
            headers={"content-type": "text/html; charset=utf-8"},
        )
        page = session.execute(
            select(Page).where(Page.site_id == site.id, Page.url == url)
        ).scalar_one_or_none()
        if page is None:
            page = Page(
                workspace_id=workspace.id,
                site_id=site.id,
                url=url,
                url_path=demo_page.path,
                first_seen_at=now,
                discovered_via="seed",
                depth=0 if demo_page.path == "/" else demo_page.path.count("/"),
            )
            session.add(page)
            session.flush()
        page.status_code = demo_page.status_code
        page.response_time_ms = 120 + (len(demo_page.path) % 80)
        page.final_url = url
        page.content_type = "text/html"
        page.last_crawled_at = now
        page.last_crawl_run_id = crawl_run.id
        page.data_source = FIXTURE_SOURCE
        page.is_active = True
        for key, value in extract.as_page_fields().items():
            setattr(page, key, value)
        session.add(
            PageSnapshot(
                workspace_id=workspace.id,
                site_id=site.id,
                page_id=page.id,
                crawl_run_id=crawl_run.id,
                captured_at=now,
                status_code=demo_page.status_code,
                response_time_ms=page.response_time_ms,
                final_url=url,
                title=extract.title,
                meta_description=extract.meta_description,
                h1=extract.h1,
                canonical_url=extract.canonical_url,
                word_count=extract.word_count,
                content_fingerprint=extract.content_fingerprint,
                headings=extract.headings,
                json_ld_types=extract.json_ld_types,
                json_ld_valid=extract.json_ld_valid,
                issues=extract.issues,
                inferred_indexable=extract.inferred_indexable,
                indexability_reasons=extract.indexability_reasons,
                visible_text_excerpt=extract.visible_text_excerpt,
                data_source=FIXTURE_SOURCE,
            )
        )
        fetched += 1
        if fetched % 500 == 0:
            session.flush()

    crawl_run.pages_discovered = fetched
    crawl_run.pages_fetched = fetched
    crawl_run.issues_summary = {
        "issues": {},
        "notes": [
            "Synthetic fixture crawl. No HTTP request was made: the fixture HTML is passed through "
            "the same extractor the live crawler uses."
        ],
    }
    session.flush()
    return crawl_run


def _seed_search(
    session: Session,
    workspace: Workspace,
    site: Site,
    business: DemoBusiness,
    *,
    days: int,
    end_date: date | None,
    extra_queries: int = 0,
) -> SearchImport:
    from ..gsc.client import final_data_through

    final_through = end_date or final_data_through()
    start = final_through - timedelta(days=days - 1)
    record = SearchImport(
        workspace_id=workspace.id,
        site_id=site.id,
        source=FIXTURE_SOURCE,
        grain="page_query_daily",
        property_id=site.gsc_property_id,
        status="succeeded",
        filename=f"fixture:{business.key}",
        period_start=start,
        period_end=final_through,
        is_aggregate_period=False,
        coverage_notes=(
            "Synthetic demonstration data generated by RankSEO's seed command. Not real Search "
            "Console data from any website."
        ),
        finished_at=utcnow(),
    )
    session.add(record)
    session.flush()

    queries = list(business.queries)
    rng = _rng(f"{business.key}:extra")
    for index in range(extra_queries):
        city = business.served_cities[index % len(business.served_cities)]
        service = business.served_services[index % len(business.served_services)]
        page = business.pages[index % len(business.pages)]
        queries.append(
            DemoQuery(
                query=f"{service} {city} scale {index:05d}",
                impressions=rng.randint(1, 40),
                ctr=round(rng.uniform(0.002, 0.08), 4),
                position=round(rng.uniform(3.0, 45.0), 1),
                page_path=page.path,
                device=("mobile", "desktop", "tablet")[index % 3],
                prior_factor=round(rng.uniform(0.7, 1.4), 2),
            )
        )

    query_rows: list[DailyRow] = []
    page_rows: dict[tuple[date, str], DailyRow] = {}
    site_rows: dict[date, DailyRow] = {}
    window = 28
    current_start = final_through - timedelta(days=window - 1)

    for demo_query in queries:
        rng = _rng(f"{business.key}:{demo_query.query}:{demo_query.page_path}")
        url = business.url_prefix.rstrip("/") + demo_query.page_path
        for offset in range(days):
            day = start + timedelta(days=offset)
            in_current = day >= current_start
            factor = 1.0 if in_current else demo_query.prior_factor
            # Weekly seasonality: students and founders search less at weekends.
            weekday_factor = 0.72 if day.weekday() >= 5 else 1.0
            base = demo_query.impressions / window * factor * weekday_factor
            impressions = max(0, int(round(base * rng.uniform(0.75, 1.25))))
            if impressions == 0:
                continue
            clicks = 0
            for _ in range(impressions):
                if rng.random() < demo_query.ctr:
                    clicks += 1
            clicks = min(clicks, impressions)
            position = max(1.0, demo_query.position * rng.uniform(0.9, 1.1))
            row = DailyRow(
                date=day,
                clicks=clicks,
                impressions=impressions,
                sum_top_position=position * impressions,
                page_url=url,
                query=demo_query.query,
                device=demo_query.device,
                country="gbr" if business.key == "accommodation" else "ind",
            )
            query_rows.append(row)

            page_key = (day, url)
            page_row = page_rows.get(page_key)
            if page_row is None:
                page_rows[page_key] = DailyRow(
                    date=day,
                    clicks=clicks,
                    impressions=impressions,
                    sum_top_position=row.sum_top_position,
                    page_url=url,
                )
            else:
                page_row.clicks += clicks
                page_row.impressions += impressions
                page_row.sum_top_position += row.sum_top_position

            site_row = site_rows.get(day)
            if site_row is None:
                site_rows[day] = DailyRow(
                    date=day,
                    clicks=clicks,
                    impressions=impressions,
                    sum_top_position=row.sum_top_position,
                )
            else:
                site_row.clicks += clicks
                site_row.impressions += impressions
                site_row.sum_top_position += row.sum_top_position

    ingest_page_query_daily(
        session,
        site=site,
        rows=query_rows,
        source=FIXTURE_SOURCE,
        import_id=record.id,
        final_through=final_through,
    )
    ingest_page_daily(
        session,
        site=site,
        rows=list(page_rows.values()),
        source=FIXTURE_SOURCE,
        import_id=record.id,
        final_through=final_through,
    )
    ingest_site_daily(
        session,
        site=site,
        rows=list(site_rows.values()),
        source=FIXTURE_SOURCE,
        import_id=record.id,
        final_through=final_through,
    )
    update_watermark(
        session,
        site=site,
        source=FIXTURE_SOURCE,
        ingested_dates=[row.date for row in site_rows.values()],
        final_through=final_through,
    )
    record.rows_received = len(query_rows)
    record.rows_accepted = len(query_rows)
    session.flush()
    return record


def business_by_key(key: str) -> DemoBusiness:
    for business in DEMO_BUSINESSES:
        if business.key == key:
            return business
    raise KeyError(f"Unknown demo business: {key}")


def all_keys() -> Iterable[str]:
    return (business.key for business in DEMO_BUSINESSES)
