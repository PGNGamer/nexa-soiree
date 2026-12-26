%post --erroronfail
# The installer lists the main drive and /boot as read-only. Soiree's own files are
# already protected another way, but apps, settings and updates must be saved.
sed -i -E -e '/^[^#[:space:]]+[[:space:]]+\/[[:space:]]/d' \
    -e 's/^([^#[:space:]]+[[:space:]]+\/boot[[:space:]]+[[:alnum:]]+[[:space:]]+)ro([[:space:],])/\1defaults\2/' /etc/fstab
! grep -E '^[^#]+[[:space:]]ro([[:space:],]|$)' /etc/fstab

# The installer also switches the PC to text mode when it sees no ordinary desktop
ln -sfn /usr/lib/systemd/system/graphical.target /etc/systemd/system/default.target
%end
