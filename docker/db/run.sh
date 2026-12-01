#!/bin/sh

# Start the stats recollection
if [ "$ENABLE_STATS" = "" ] || [ "$ENABLE_STATS" = "true" ]; then
	while /bin/true; do
		# List all the TCP connections that are established at the RethinkDB port
		ss -Htpn -o state established '( sport = :28015 )' | \
		    # Get only the remote IP address
		    gawk '{ print gensub(/.*\[.*:([0-9]+.*)\].*/, "\\1", "g", $4) }' | \
		    # Get the number of unique IP addresses
		    sort | uniq -c | \
		    # Print the information in Prometheus format
		    awk '{ print "rethinkdb_server_client_connections_ip{ip=\"" $2 "\"} " $1}' | \
		    # Save the result to the pertinent directory and pretty
		    sponge > /var/lib/node-exporter/rethinkdb.prom.$$

		# Make the stats extraction atomic
		mv /var/lib/node-exporter/rethinkdb.prom.$$ /var/lib/node-exporter/rethinkdb.prom

		sleep 30

	done & # Run the loop in the background
fi

[ -n "$RETHINKDB_ADMIN_PASSWORD" ] || {
	echo "RETHINKDB_ADMIN_PASSWORD is empty: refusing to start an open database" >&2
	exit 1
}

install -m 600 /dev/null /tmp/rethinkdb.conf
{
	echo "bind=all"
	# Any container could otherwise join as a cluster peer and read everything
	echo "bind-cluster=127.0.0.1"
	echo "cores=64"
	# Sets the password while admin has none, and is ignored from then on
	echo "initial-password=$RETHINKDB_ADMIN_PASSWORD"
	# The web console acts as admin without asking for any password
	[ "$USAGE" = "devel" ] || echo "no-http-admin"
} > /tmp/rethinkdb.conf

rm -f /tmp/isard-db-provisioned
(python /provision.py && touch /tmp/isard-db-provisioned) &

rethinkdb --config-file /tmp/rethinkdb.conf
