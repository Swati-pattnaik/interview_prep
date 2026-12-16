ROOT := $(shell pwd)
PY := $(ROOT)/.venv/bin/python
LABEL := com.interviewprep
PLIST := $(HOME)/Library/LaunchAgents/$(LABEL).plist
UID := $(shell id -u)

.PHONY: setup run test email install start stop restart uninstall status logs

setup:            ## create venv, install deps, init db
	test -d .venv || /opt/homebrew/bin/python3 -m venv .venv
	$(PY) -m pip install -q -r requirements.txt
	$(PY) -m app.cli init

run:              ## run in the foreground (dev)
	$(PY) -m uvicorn app.main:app --host 127.0.0.1 --port 8765 --reload

test:
	$(PY) -m pytest -q

email:            ## store Gmail app password in Keychain
	./scripts/setup_email.sh

install: setup    ## install + start background service (starts at login, restarts on crash)
	mkdir -p $(HOME)/Library/Logs/interview-prep $(HOME)/Library/LaunchAgents
	sed -e 's|__ROOT__|$(ROOT)|g' -e 's|__HOME__|$(HOME)|g' scripts/$(LABEL).plist.tmpl > $(PLIST)
	-launchctl bootout gui/$(UID)/$(LABEL) 2>/dev/null && sleep 3
	launchctl enable gui/$(UID)/$(LABEL)
	launchctl bootstrap gui/$(UID) $(PLIST)
	@echo "Running at http://127.0.0.1:8765"

start:            ## start again after `make stop`
	launchctl enable gui/$(UID)/$(LABEL)
	launchctl bootstrap gui/$(UID) $(PLIST)

stop:             ## stop and keep it stopped (also across logins) until `make start`
	launchctl disable gui/$(UID)/$(LABEL)
	launchctl bootout gui/$(UID)/$(LABEL)

restart:
	launchctl kickstart -k gui/$(UID)/$(LABEL)

uninstall:        ## stop and remove the service (data is kept)
	-launchctl bootout gui/$(UID)/$(LABEL)
	rm -f $(PLIST)

status:
	@launchctl print gui/$(UID)/$(LABEL) | grep -E 'state|pid|last exit' || echo "not running"
	@curl -s http://127.0.0.1:8765/api/status; echo

logs:
	tail -f $(HOME)/Library/Logs/interview-prep/app.log
