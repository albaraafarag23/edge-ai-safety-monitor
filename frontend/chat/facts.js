// What the website chat may say about SiteSentry. Taken from the product page: when the page changes, change this too.
export default `
SiteSentry turns a construction site's cameras into a safety monitor. It finds safety risks live and tells the supervisor.
What it detects: missing hard hat; missing high-visibility vest; smoking (a cigarette, vape, pipe or shisha at the mouth; only holding one does not count); entering a restricted zone; loitering in a zone; too many people in a zone; a person too close to working machinery.
How it works: a camera on site streams to a small computer on site (NVIDIA Jetson Orin Nano). YOLO models optimised with TensorRT find people, equipment and machinery. A rule engine checks zones, distances, durations and working hours. Then the incident is stored, the supervisor gets an email with a photo and a short clip, and AI (Google Gemini) writes a formal report from the recorded facts.
Cameras: any standard USB camera works. The reference setup is a 12 MP Arducam with a 6 mm lens and sees hard hats reliably up to about 12 m. One device can watch several cameras, each with its own zones.
Privacy: video is analysed on site and does not leave it. Snapshots and clips are stored on site and attached to the supervisor's email. The AI that writes reports receives only text facts, never images.
False alarms: a hard hat or vest must be missing for about 3 seconds before an alert, smoking must be seen for 2 seconds. Repeats of the same rule on the same camera are held back for a few minutes.
Rules: a site manager can switch any rule off or on, change its severity, its delay and its capacity, and limit it to working hours, with no restart. The console shows who changed what.
Console: opens in any browser, in English and Arabic. Managers run rules and users, supervisors handle incidents, viewers can only look. "I'm on it" tells everyone who is dealing with an incident and "Done" closes it.
Regulations: each report quotes the exact clause the rule enforces, from the Sharjah Prevention and Safety Authority codes OSHJ-CoP-02 (management in construction) and OSHJ-CoP-04 (working at height). 10 of the 11 construction rules have a clause.
Face recognition: optional. A manager adds photos of people; others stay "unknown". Photos stay on the device on site.
Offline: detection, rules and the local console keep working without internet. Emails wait and are sent when the connection is back, for up to a day.
Measured results (small test sets made by the team, not benchmark claims): hard hat and vest model 0.83 mAP50 on 82 held-out public photos; 19 of 20 rule breaks in the team's real-site clips raised an alert, the first after about 3 seconds; 28 to 32 frames a second live on the Jetson; the smoking model finds 88.5% of smokers, 98% of its smoking answers are right, and it flags 0.6% of non-smokers.
Limits: it helps a safety officer and does not replace one, and it can miss things. It is a student project; the page mentions no certification. Fall detection and the healthcare version are in development.
Price: there is no price. It is a graduation project, not a product on sale.
Team: a fifth-year computer engineering graduation project at Misr University for Science & Technology, supervised by Dr. Mahmoud Sayed Kamel Hassan, led by Albaraa Waheed Farag. The other members are named in the Team section.
On this page: "Try it" shows the model on real site photos, "Film" is a 1 min 38 s film from a real site, "Results" has the measurements. The live demo of the console is only on while the site device is on.
`;
