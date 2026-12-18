package authentication

import (
	"context"
	"errors"
	"fmt"
	"net/mail"
	"slices"
	"strings"
	"time"

	"gitlab.com/isard/isardvdi/authentication/model"
	"gitlab.com/isard/isardvdi/authentication/provider"
	"gitlab.com/isard/isardvdi/authentication/provider/types"
	"gitlab.com/isard/isardvdi/authentication/providermanager"
	"gitlab.com/isard/isardvdi/authentication/token"
	"gitlab.com/isard/isardvdi/pkg/db"
	apiv4 "gitlab.com/isard/isardvdi/pkg/gen/oas/apiv4"
	sessionsv1 "gitlab.com/isard/isardvdi/pkg/gen/proto/go/sessions/v1"
	"gitlab.com/isard/isardvdi/pkg/ogenclient"
)

func (a *Authentication) Login(ctx context.Context, prv, categoryID string, args provider.LoginArgs, remoteAddr string) (string, string, error) {
	if args.Redirect == nil {
		redirect := ""
		args.Redirect = &redirect
	} else {
		*args.Redirect = validateRedirect(*args.Redirect)
	}

	// Check if the user sends a token. Submitted credentials always take precedence
	if args.Token != nil && args.FormUsername == nil && args.FormPassword == nil {
		typ, err := token.GetTokenType(*args.Token)
		if err != nil {
			return "", "", fmt.Errorf("get the JWT token type: %w", err)
		}

		switch typ {
		case token.TypeRegister:
			return a.finishRegister(ctx, remoteAddr, *args.Token, *args.Redirect)

		case token.TypeReRegister:
			return a.finishReRegister(ctx, remoteAddr, *args.Token, *args.Redirect)

		case token.TypeDisclaimerAcknowledgementRequired:
			return a.finishDisclaimerAcknowledgement(ctx, remoteAddr, *args.Token, *args.Redirect)

		case token.TypePasswordResetRequired:
			return a.finishPasswordReset(ctx, remoteAddr, *args.Token, *args.Redirect)

		case token.TypeCategorySelect:
			return a.finishCategorySelect(ctx, remoteAddr, categoryID, *args.Token, *args.Redirect)
		}
	}

	// Get the provider.
	p := a.Provider(prv, categoryID)

	// Log in.
	g, secondary, u, redirect, ss, lErr := p.Login(ctx, categoryID, args)
	if lErr != nil {
		a.Log.Info().Str("prv", p.String()).Str("ip", remoteAddr).Err(lErr).Msg("login failed")

		return "", "", fmt.Errorf("login: %w", lErr)
	}

	// If the provider forces us to redirect, do it.
	if redirect != "" {
		return "", redirect, nil
	}

	// If the provider returns a token return it.
	if ss != "" {
		return ss, redirect, nil
	}

	// Continue with the login process, passing the redirect path that has been
	// requested by the user.
	return a.startLogin(ctx, remoteAddr, p, categoryID, g, secondary, u, *args.Redirect)
}

func (a *Authentication) Callback(ctx context.Context, ss string, args provider.CallbackArgs, remoteAddr string) (string, string, error) {
	claims, err := token.ParseCallbackToken(a.Secret, ss)
	if err != nil {
		return "", "", fmt.Errorf("parse callback state: %w", err)
	}

	// Get the provider.
	p := a.Provider(claims.Provider, claims.CategoryID)

	// Callback.
	g, secondary, u, redirect, ss, cErr := p.Callback(ctx, claims, args)
	if cErr != nil {
		a.Log.Info().Str("prv", p.String()).Str("ip", remoteAddr).Err(cErr).Msg("callback failed")

		return "", "", fmt.Errorf("callback: %w", cErr)
	}

	if redirect == "" {
		redirect = claims.Redirect
	}

	// If the provider returns a token return it.
	if ss != "" {
		return ss, redirect, nil
	}

	return a.startLogin(ctx, remoteAddr, p, claims.CategoryID, g, secondary, u, redirect)
}

func (a *Authentication) startLogin(ctx context.Context, remoteAddr string, p provider.Provider, categoryID string, g *model.Group, secondary []*model.Group, data *types.ProviderUserData, redirect string) (string, string, error) {
	// Users are looked up by UID, so an empty one would match whichever user
	// was stored with an empty UID first.
	if data.UID == "" {
		return "", "", fmt.Errorf("provider %s, category %s: %w", data.Provider, data.Category, ErrEmptyUserUID)
	}

	u := data.ToUser()

	c := &model.Category{ID: u.Category}
	c, err := c.Load(ctx, a.DB)
	if err != nil {
		return "", "", fmt.Errorf("get category: %w", err)
	}

	// The managers of a category configure its custom providers, so only the global ones can place users in another category.
	if u.Category != categoryID {
		source, _ := providermanager.ProviderConfigSource(c.Authentication, u.Provider)

		loginSource := model.CategoryAuthenticationConfigSourceGlobal
		if categoryID != "" {
			loginCategory := &model.Category{ID: categoryID}
			loginCategory, err = loginCategory.Load(ctx, a.DB)
			if err != nil {
				return "", "", fmt.Errorf("get login category: %w", err)
			}

			loginSource, _ = providermanager.ProviderConfigSource(loginCategory.Authentication, u.Provider)
		}

		if source == model.CategoryAuthenticationConfigSourceCustom || loginSource == model.CategoryAuthenticationConfigSourceCustom {
			a.Log.Info().Str("usr", u.UID).Str("category", u.Category).
				Str("login_category", categoryID).Str("provider", u.Provider).
				Msg("login rejected: a custom category provider can't place the user in another category")
			return "", "", provider.ErrUserDisallowed
		}
	}

	// Check per-provider category authentication configuration.
	var (
		providerConfigured bool
		providerDisabled   bool
		emailRestriction   model.CategoryAuthenticationEmailDomainRestriction
		maxRole            model.Role
	)

	if c.Authentication != nil {
		switch u.Provider {
		case types.ProviderLocal:
			if c.Authentication.Local != nil {
				providerConfigured = true
				providerDisabled = c.Authentication.Local.Disabled
				emailRestriction = c.Authentication.Local.EmailDomainRestriction
				maxRole = c.Authentication.Local.MaxRole
			}
		case types.ProviderLDAP:
			if c.Authentication.LDAP != nil {
				providerConfigured = true
				providerDisabled = c.Authentication.LDAP.Disabled
				emailRestriction = c.Authentication.LDAP.EmailDomainRestriction
				maxRole = c.Authentication.LDAP.MaxRole.OrCustomDefault(c.Authentication.LDAP.ConfigSource)
			}
		case types.ProviderSAML:
			if c.Authentication.SAML != nil {
				providerConfigured = true
				providerDisabled = c.Authentication.SAML.Disabled
				emailRestriction = c.Authentication.SAML.EmailDomainRestriction
				maxRole = c.Authentication.SAML.MaxRole.OrCustomDefault(c.Authentication.SAML.ConfigSource)
			}
		case types.ProviderGoogle:
			if c.Authentication.Google != nil {
				providerConfigured = true
				providerDisabled = c.Authentication.Google.Disabled
				emailRestriction = c.Authentication.Google.EmailDomainRestriction
				maxRole = c.Authentication.Google.MaxRole.OrCustomDefault(c.Authentication.Google.ConfigSource)
			}
		}
	}

	// If there's specific configuration in the category for this provider, take it into account.
	// Also, never lock out the default admin user, so it can recover fucked up configurations.
	if providerConfigured && !isDefaultAdmin(u) {
		// If the category has this provider disabled, don't let the user in.
		if providerDisabled {
			return "", "", provider.ErrUserDisallowed
		}

		// If there are email domain restrictions, check the user is in the allowed domains.
		if emailRestriction.Enabled {
			if u.Email != "" {
				// Parse the email address of the user.
				addr, err := mail.ParseAddress(u.Email)
				if err != nil {
					return "", "", fmt.Errorf("parse user email address: '%s': %w", u.Email, err)
				}

				// Check the position of the last @ in the email address.
				// We check for the last @ because `"user@something"@example.com` is a valid address https://stackoverflow.com/a/12355882
				at := strings.LastIndex(addr.Address, "@")
				// Get the domain from the email address after the last @.
				domain := u.Email[at+1:]

				// If the domain is not in the allowed domains, return an error.
				if !slices.Contains(emailRestriction.Allowed, domain) {
					return "", "", provider.ErrUserDisallowed
				}

			} else {
				// If the user doesn't have an email, and the restriction is enabled, return an error.
				return "", "", provider.ErrUserDisallowed
			}
		}
	}

	// Call SaveEmail for user data provisioning provider, due to p is form when ldap and local.
	if !a.Provider(u.Provider, u.Category).SaveEmail() {
		u.Email = ""
	}

	// p is the form wrapper when the login comes from the form; ask the provider
	// that has authenticated the user instead.
	if p.String() == types.ProviderForm {
		p = a.Provider(u.Provider, u.Category)
	}

	dbUser, uExists, err := u.FindExisting(ctx, a.DB)
	if err != nil {
		return "", "", fmt.Errorf("check if user exists: %w", err)
	}

	// Remove weird characters from the user and group names.
	normalizeIdentity(g, u)

	// Flag to track if we need to update existing user.
	var needsUpdate bool
	if uExists {
		provided := *u
		*u = *dbUser

		// Sync the role and groups only if the provider can manage the guessed
		// role. If it can only manage the stored one, the new role and groups
		// have to come through the registration code flow.
		var syncRoleAndGroups bool
		if provided.Role != "" || g != nil {
			syncRoleAndGroups = p.AutoRegister(&provided)
			if !syncRoleAndGroups && p.AutoRegister(dbUser) {
				ss, err := token.SignReRegisterToken(a.Secret, &provided)

				a.Log.Info().Err(err).Str("usr", provided.UID).Msg("re-register token signed for existing user")

				return ss, redirect, err
			}
		}

		if provided.Name != "" && u.Name != provided.Name {
			needsUpdate = true
			u.Name = provided.Name
		}

		if provided.Username != "" && u.Username != provided.Username {
			needsUpdate = true
			u.Username = provided.Username
		}

		if provided.Photo != "" && u.Photo != provided.Photo {
			needsUpdate = true
			u.Photo = provided.Photo
		}

		if provided.Email != "" && u.Email != provided.Email {
			needsUpdate = true
			u.Email = provided.Email
			u.EmailVerified = nil
			u.EmailVerificationToken = ""
		}

		if syncRoleAndGroups {
			upd := &apiv4.AdminUserUpdateData{}
			needsSync := false

			if provided.Role != "" && u.Role != provided.Role {
				upd.Role = apiv4.NewOptNilString(string(provided.Role))
				needsSync = true
				u.Role = provided.Role
			}

			if g != nil {
				if err := a.registerGroups(ctx, g, secondary); err != nil {
					return "", "", err
				}

				secondaryGroups := make([]string, 0, len(secondary))
				for _, group := range secondary {
					secondaryGroups = append(secondaryGroups, group.ID)
				}

				if u.Group != g.ID || !slices.Equal(u.SecondaryGroups, secondaryGroups) {
					upd.Group = apiv4.NewOptNilString(g.ID)
					upd.SecondaryGroups = apiv4.NewOptNilStringArray(secondaryGroups)
					needsSync = true
					u.Group = g.ID
					u.SecondaryGroups = secondaryGroups
				}
			}

			if needsSync {
				rsp, err := a.API.AdminUpdateUser(ctx, upd, apiv4.AdminUpdateUserParams{UserID: u.ID})
				if err != nil {
					return "", "", fmt.Errorf("sync the role and groups through apiv4: %w", err)
				}

				if _, ok := rsp.(*apiv4.AdminUpdateUserNoContent); !ok {
					return "", "", fmt.Errorf("sync the role and groups through apiv4: %w", ogenclient.AsAPIError(rsp))
				}
			}
		}
	}

	// The default admin is exempt so a bad cap cannot lock it out.
	if providerConfigured && !isDefaultAdmin(u) && maxRole != "" && u.Role.HasMorePrivileges(maxRole) {
		a.Log.Info().Str("usr", u.UID).Str("cat", u.Category).
			Str("role", string(u.Role)).
			Msg("login rejected: role exceeds category provider max_role")
		return "", "", provider.ErrInvalidCredentials
	}

	if !uExists {
		// Manual registration.
		if !p.AutoRegister(u) {
			// If the user has logged in correctly, but doesn't exist in the DB, they have to register first!
			ss, err := token.SignRegisterToken(a.Secret, u)

			a.Log.Info().Err(err).Str("usr", u.UID).Msg("register token signed")

			return ss, redirect, err
		}

		// Automatic group registration!
		if g != nil {
			if err := a.registerGroups(ctx, g, secondary); err != nil {
				return "", "", err
			}

			// Set the user group to the new group created.
			u.Group = g.ID
			for _, group := range secondary {
				u.SecondaryGroups = append(u.SecondaryGroups, group.ID)
			}
		}

		// Automatic registration!
		if err := a.registerUser(ctx, u); err != nil {
			return "", "", fmt.Errorf("auto register user: %w", err)
		}
	} else if needsUpdate {
		// Update existing user if provider name has changed.
		if err := u.Update(ctx, a.DB); err != nil {
			return "", "", fmt.Errorf("update user: %w", err)
		}
	}

	return a.finishLogin(ctx, remoteAddr, u, redirect)
}

func (a *Authentication) finishLogin(ctx context.Context, remoteAddr string, u *model.User, redirect string) (string, string, error) {
	// Check if the user is disabled.
	if !u.Active {
		return "", "", provider.ErrUserDisabled
	}

	// Check if the user needs to acknowledge the disclaimer.
	dsclRsp, err := a.API.AdminCheckDisclaimer(ctx, apiv4.AdminCheckDisclaimerParams{UserID: u.ID})
	if err != nil {
		return "", "", fmt.Errorf("check if the user needs to accept the disclaimer: %w", err)
	}
	dsclCheck, ok := dsclRsp.(*apiv4.RequiredCheckResponse)
	if !ok {
		return "", "", fmt.Errorf("check if the user needs to accept the disclaimer: unexpected response type %T", dsclRsp)
	}
	if dsclCheck.Required {
		ss, err := token.SignDisclaimerAcknowledgementRequiredToken(a.Secret, u.ID)
		if err != nil {
			return "", "", err
		}

		return ss, redirect, nil
	}

	// Check if the user needs to migrate themselves.
	mgrtRsp, err := a.API.AdminCheckMigrationRequired(ctx, apiv4.AdminCheckMigrationRequiredParams{UserID: u.ID})
	if err != nil {
		return "", "", fmt.Errorf("check if the user needs to migrate: %w", err)
	}
	mgrtCheck, ok := mgrtRsp.(*apiv4.RequiredCheckResponse)
	if !ok {
		return "", "", fmt.Errorf("check if the user needs to migrate: unexpected response type %T", mgrtRsp)
	}
	if mgrtCheck.Required {
		ss, err := token.SignUserMigrationRequiredToken(a.Secret, u.ID)
		if err != nil {
			return "", "", err
		}

		return ss, redirect, nil
	}

	// Check if the user has the email verified.
	vfEmailRsp, err := a.API.AdminCheckEmailVerification(ctx, apiv4.AdminCheckEmailVerificationParams{UserID: u.ID})
	if err != nil {
		return "", "", fmt.Errorf("check if the user needs to verify the email: %w", err)
	}
	vfEmailCheck, ok := vfEmailRsp.(*apiv4.RequiredCheckResponse)
	if !ok {
		return "", "", fmt.Errorf("check if the user needs to verify the email: unexpected response type %T", vfEmailRsp)
	}
	if vfEmailCheck.Required {
		ss, err := token.SignEmailVerificationRequiredToken(a.Secret, u)
		if err != nil {
			return "", "", err
		}

		return ss, redirect, nil
	}

	pwdRstRsp, err := a.API.AdminCheckPasswordResetRequired(ctx, apiv4.AdminCheckPasswordResetRequiredParams{UserID: u.ID})
	if err != nil {
		return "", "", fmt.Errorf("check if the user needs to reset the password: %w", err)
	}
	pwdRstCheck, ok := pwdRstRsp.(*apiv4.RequiredCheckResponse)
	if !ok {
		return "", "", fmt.Errorf("check if the user needs to reset the password: unexpected response type %T", pwdRstRsp)
	}
	if pwdRstCheck.Required {
		ss, err := token.SignPasswordResetRequiredToken(a.Secret, u.ID)
		if err != nil {
			return "", "", err
		}

		return ss, redirect, nil
	}

	// Set the last accessed time of the user.
	u.Accessed = float64(time.Now().Unix())

	// Load the rest of the data of the user from the DB without overriding the data provided by the
	// login provider.
	u2 := &model.User{ID: u.ID}
	if err := u2.Load(ctx, a.DB); err != nil {
		return "", "", fmt.Errorf("load user from DB: %w", err)
	}

	u.LoadWithoutOverride(u2)
	normalizeIdentity(nil, u)

	// Update the user in the DB with the latest data.
	if err := u.Update(ctx, a.DB); err != nil {
		return "", "", fmt.Errorf("update user in the DB: %w", err)
	}

	// Create the session.
	sess, err := a.Sessions.New(ctx, &sessionsv1.NewRequest{
		UserId:     u.ID,
		RemoteAddr: remoteAddr,
	})
	if err != nil {
		return "", "", fmt.Errorf("create the session: %w", err)
	}

	ss, err := token.SignLoginToken(a.Secret, sess.Time.ExpirationTime.AsTime(), sess.GetId(), u)
	if err != nil {
		return "", "", err
	}

	// Call API to check if the user has fullpage notifications pending, if so redirect to /notifications/login.
	rsp, err := a.API.AdminGetUserNotificationDisplays(ctx, apiv4.AdminGetUserNotificationDisplaysParams{UserID: u.ID, Trigger: apiv4.NotificationTriggerEnumLogin})
	if err != nil {
		return "", "", fmt.Errorf("check if the user has notifications pending: %w", err)
	}
	notifDisplays, ok := rsp.(*apiv4.AdminUserDisplaysResponse)
	if !ok {
		return "", "", fmt.Errorf("check if the user has notifications pending: unexpected response type %T", rsp)
	}

	a.Log.Info().Str("rsp", fmt.Sprintf("%v", notifDisplays.Displays)).Msg("notifications displays")
	for _, display := range notifDisplays.Displays {
		if display == apiv4.NotificationDisplayEnumFullpage {
			redirect = "/notifications/login"
			break
		}
	}

	a.Log.Info().Str("usr", u.ID).Str("ip", remoteAddr).Str("redirect", redirect).Msg("login succeeded")

	return ss, redirect, nil
}

func (a *Authentication) finishRegister(ctx context.Context, remoteAddr, ss, redirect string) (string, string, error) {
	claims, err := token.ParseRegisterToken(a.Secret, ss)
	if err != nil {
		return "", "", err
	}

	u := &model.User{
		Provider: claims.Provider,
		Category: claims.CategoryID,
		UID:      claims.UserID,
	}
	if err := u.LoadWithoutID(ctx, a.DB); err != nil {
		if errors.Is(err, db.ErrNotFound) {
			return "", "", errors.New("user not registered")
		}

		return "", "", fmt.Errorf("load user from db: %w", err)
	}

	ss, redirect, err = a.finishLogin(ctx, remoteAddr, u, redirect)
	if err != nil {
		return "", "", err
	}

	a.Log.Info().Str("usr", u.ID).Msg("register succeeded")

	return ss, redirect, nil
}

func (a *Authentication) finishReRegister(ctx context.Context, remoteAddr, ss, redirect string) (string, string, error) {
	claims, err := token.ParseReRegisterToken(a.Secret, ss)
	if err != nil {
		return "", "", err
	}

	u := &model.User{
		Provider: claims.Provider,
		Category: claims.CategoryID,
		UID:      claims.UserID,
	}
	if err := u.LoadWithoutID(ctx, a.DB); err != nil {
		if errors.Is(err, db.ErrNotFound) {
			return "", "", errors.New("user not registered")
		}

		return "", "", fmt.Errorf("load user from db: %w", err)
	}

	p := a.Provider(claims.Provider, claims.CategoryID)
	guessed := &model.User{
		Provider: claims.Provider,
		Category: claims.CategoryID,
		UID:      claims.UserID,
		Role:     model.Role(claims.RoleID),
	}
	if !p.AutoRegister(guessed) && p.AutoRegister(u) {
		ss, err := token.SignReRegisterToken(a.Secret, guessed)

		a.Log.Info().Err(err).Str("usr", u.ID).Msg("re-register not resolved, code did not lift the restriction")

		return ss, redirect, err
	}

	ss, redirect, err = a.finishLogin(ctx, remoteAddr, u, redirect)
	if err != nil {
		return "", "", err
	}

	a.Log.Info().Str("usr", u.ID).Msg("re-register succeeded")

	return ss, redirect, nil
}

func (a *Authentication) finishDisclaimerAcknowledgement(ctx context.Context, remoteAddr, ss, redirect string) (string, string, error) {
	claims, err := token.ParseDisclaimerAcknowledgementRequiredToken(a.Secret, ss)
	if err != nil {
		return "", "", err
	}

	u := &model.User{ID: claims.UserID}
	if err := u.Load(ctx, a.DB); err != nil {
		return "", "", fmt.Errorf("load user from db: %w", err)
	}

	return a.finishLogin(ctx, remoteAddr, u, redirect)
}

func (a *Authentication) finishPasswordReset(ctx context.Context, remoteAddr, ss, redirect string) (string, string, error) {
	claims, err := token.ParsePasswordResetRequiredToken(a.Secret, ss)
	if err != nil {
		return "", "", err
	}

	u := &model.User{ID: claims.UserID}
	if err := u.Load(ctx, a.DB); err != nil {
		return "", "", fmt.Errorf("load user from db: %w", err)
	}

	return a.finishLogin(ctx, remoteAddr, u, redirect)
}

func (a *Authentication) finishCategorySelect(ctx context.Context, remoteAddr, categoryID, ss, redirect string) (string, string, error) {
	claims, err := token.ParseCategorySelectToken(a.Secret, ss)
	if err != nil {
		return "", "", err
	}

	if !slices.ContainsFunc(claims.Categories, func(c token.CategorySelectClaimsCategory) bool {
		return c.ID == categoryID
	}) {
		a.Log.Info().Str("usr", claims.User.UID).Str("category", categoryID).
			Msg("login rejected: the selected category isn't one of the token categories")
		return "", "", provider.ErrUserDisallowed
	}

	p := a.Provider(claims.User.Provider, categoryID)

	loginCategoryID := claims.User.Category

	u := &claims.User
	u.Category = categoryID

	var g *model.Group
	secondary := []*model.Group{}
	if claims.RawGroups != nil && len(*claims.RawGroups) != 0 {
		var err *provider.ProviderError
		g, secondary, err = p.GuessGroups(ctx, u, *claims.RawGroups)
		if err != nil && !errors.Is(err, provider.ErrInvalidIDP) {
			return "", "", fmt.Errorf("guess groups from token: %w", err)
		}
	}

	// Always call GuessRole, even with empty rawRoles: when the IdP doesn't
	// provide role attributes (FieldRole is empty), GuessRole falls back to
	// RoleDefault. Without this, auto-registered users end up with an empty
	// role and registration fails.
	// ErrInvalidIDP is ignored because the provider might not support role
	// guessing; in that case the role will come from the existing DB user.
	rawRoles := []string{}
	if claims.RawRoles != nil {
		rawRoles = *claims.RawRoles
	}
	var roleErr *provider.ProviderError
	u.Role, roleErr = p.GuessRole(ctx, u, rawRoles)
	if roleErr != nil && !errors.Is(roleErr, provider.ErrInvalidIDP) {
		return "", "", fmt.Errorf("guess role from token: %w", roleErr)
	}

	return a.startLogin(ctx, remoteAddr, p, loginCategoryID, g, secondary, u, redirect)
}

func isDefaultAdmin(u *model.User) bool {
	return u.Provider == types.ProviderLocal &&
		u.Category == types.DefaultAdminCategory &&
		u.UID == types.DefaultAdminUID
}
