# Toggle & Roll

When a developer asks to plan or carry out a Flagsmith change, use the installed `toggle-roll-master` skill. Follow its instructions from the application root. In particular, call `python3 .toggle-roll/cli.py plan "<original request>" --format json` so the plan uses this project's application code and flag inventory. Show its ordered skills, evidence and questions. A request to plan authorizes local reads. Show a live preview and get explicit approval of the exact target and digest before any change to Flagsmith.
