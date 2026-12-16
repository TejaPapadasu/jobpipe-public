from jobpipe.config import GmailParser
from jobpipe.sources.gmail_alerts import parse_generic, parse_linkedin

# Synthetic LinkedIn-style alert (structure simplified; replace with a real exported .eml sample later).
LINKEDIN = """
<table><tr><td>
<a href="https://www.linkedin.com/comm/jobs/view/4012345678/?trackingId=abc">Software Engineer, New Grad</a>
<p>Anthropic · Seattle, WA</p>
<a href="https://www.linkedin.com/comm/jobs/view/4012345678/?x=1">View job</a>
</td></tr><tr><td>
<a href="https://www.linkedin.com/comm/jobs/view/4099999999/">Backend Engineer</a>
<p>Small Startup · Remote</p>
</td></tr></table>
"""


def test_linkedin_alert_parser(cfg):
    jobs = parse_linkedin(LINKEDIN, GmailParser(name="linkedin", kind="linkedin", from_contains=["linkedin.com"]), cfg)
    assert [j.title for j in jobs] == ["Software Engineer, New Grad", "Backend Engineer"]
    a, b = jobs
    assert a.company == "Anthropic" and a.location == "Seattle, WA"
    assert a.url == "https://www.linkedin.com/jobs/view/4012345678"
    assert b.source_note == "manual: LinkedIn only"


def test_generic_alert_parser(cfg):
    html = '<a href="https://jobs.careers.microsoft.com/global/en/job/1777/Software-Engineer">Software Engineer</a>' \
           '<a href="https://microsoft.com/unsubscribe">Unsubscribe</a>'
    jobs = parse_generic(html, GmailParser(name="microsoft", kind="generic", company="Microsoft", from_contains=["microsoft.com"]), cfg)
    assert len(jobs) == 1 and jobs[0].company == "Microsoft"


# Real layouts seen in LinkedIn alerts (2026-10): title link + "Company · Location" line with badges, and a card
# whose single link wraps title, company line and badges.
LINKEDIN_REAL = """
<table><tr><td><a href="https://www.linkedin.com/comm/jobs/view/111/?t=1"><img src="x"></a></td>
<td><a href="https://www.linkedin.com/comm/jobs/view/111/?t=2">Software Engineer Co-Op</a>
<p>MBTA &middot; Boston, MA</p><p>36 company alumni</p></td></tr>
<tr><td><a href="https://www.linkedin.com/comm/jobs/view/222/"><table><tr><td><div>Software Engineer Intern - Summer 2027</div></td></tr>
<tr><td><p>Siemens &middot; Raleigh, NC (Remote) Actively recruiting Fast growing</p></td></tr></table></a></td></tr>
<tr><td><a href="https://www.linkedin.com/comm/jobs/view/333/"><div>Software Intern</div>
<p>Multiply Labs &middot; San Francisco, CA (On-site) $5K-$7K / month Fast growing</p></a></td></tr></table>
"""


def test_linkedin_real_layouts(cfg):
    jobs = parse_linkedin(LINKEDIN_REAL, GmailParser(name="linkedin", kind="linkedin", from_contains=["linkedin.com"]), cfg)
    got = [(j.title, j.company, j.location) for j in jobs]
    assert got == [("Software Engineer Co-Op", "MBTA", "Boston, MA"),
                   ("Software Engineer Intern - Summer 2027", "Siemens", "Raleigh, NC (Remote)"),
                   ("Software Intern", "Multiply Labs", "San Francisco, CA (On-site)")]
