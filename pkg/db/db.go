package db

import (
	"context"
	"fmt"

	"gitlab.com/isard/isardvdi/pkg/cfg"
	r "gopkg.in/rethinkdb/rethinkdb-go.v6"
)

func New(cfg cfg.DB) (r.QueryExecutor, error) {
	// The driver identifies as admin when there is no user
	usr := cfg.Usr
	if usr == "" {
		usr = "admin"
	}

	sess, err := r.Connect(r.ConnectOpts{
		// TOOD: Cluster connections!
		Address:  cfg.Addr(),
		Username: usr,
		Password: cfg.Pwd,
		Database: cfg.DB,
	})
	if err != nil {
		return nil, fmt.Errorf("connect to the DB as %q: %w", usr, err)
	}

	return sess, nil
}

func Ping(ctx context.Context, db r.QueryExecutor) error {
	cur, err := r.Expr(1).Run(db, r.RunOpts{Context: ctx})
	if err != nil {
		return fmt.Errorf("ping the DB: %w", err)
	}
	defer cur.Close()

	var v int
	if err := cur.One(&v); err != nil {
		return fmt.Errorf("ping the DB: %w", err)
	}

	return nil
}
