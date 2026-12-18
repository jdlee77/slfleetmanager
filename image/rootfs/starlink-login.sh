# Shown at each login on the Starlink fleet image.
if [ -n "$PS1" ] && [ -z "${STARLINK_HINT_SHOWN:-}" ]; then
  export STARLINK_HINT_SHOWN=1
  if [ -f /var/lib/starlink-setup/firstboot-done ]; then
    echo "Starlink fleet: 'sudo starlink-status' shows the dashboard address; 'sudo /opt/starlink-setup/wizard.sh' changes settings."
  else
    echo "Starlink fleet: first-boot setup hasn't finished. 'sudo starlink-status' shows where it's at."
  fi
fi
