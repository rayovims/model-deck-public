CREATE TABLE `auth_limits` (
	`key` text PRIMARY KEY NOT NULL,
	`count` integer NOT NULL,
	`expiresAt` integer NOT NULL
);
--> statement-breakpoint
CREATE INDEX `auth_limits_expiry` ON `auth_limits` (`expiresAt`);--> statement-breakpoint
CREATE TABLE `auth_links` (
	`hash` text PRIMARY KEY NOT NULL,
	`email` text NOT NULL,
	`returnTo` text NOT NULL,
	`expiresAt` integer NOT NULL
);
--> statement-breakpoint
CREATE INDEX `auth_links_expiry` ON `auth_links` (`expiresAt`);--> statement-breakpoint
CREATE TABLE `auth_oauth` (
	`hash` text PRIMARY KEY NOT NULL,
	`verifier` text NOT NULL,
	`nonce` text NOT NULL,
	`returnTo` text NOT NULL,
	`expiresAt` integer NOT NULL
);
--> statement-breakpoint
CREATE INDEX `auth_oauth_expiry` ON `auth_oauth` (`expiresAt`);--> statement-breakpoint
CREATE TABLE `auth_sessions` (
	`hash` text PRIMARY KEY NOT NULL,
	`email` text NOT NULL,
	`expiresAt` integer NOT NULL
);
--> statement-breakpoint
CREATE INDEX `auth_sessions_expiry` ON `auth_sessions` (`expiresAt`);