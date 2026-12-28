CREATE TABLE `posts` (
	`id` int NOT NULL,
	`slug` varchar(64) NOT NULL,
	`author_id` int NOT NULL,
	`published` boolean NOT NULL DEFAULT false,
	CONSTRAINT `posts_id_slug_pk` PRIMARY KEY(`id`,`slug`),
	CONSTRAINT `slug_uq` UNIQUE(`slug`)
);
--> statement-breakpoint
CREATE TABLE `users` (
	`id` int AUTO_INCREMENT NOT NULL,
	`email` varchar(255) NOT NULL,
	`role` enum('admin','member') NOT NULL DEFAULT 'member',
	`body` text,
	`created_at` timestamp DEFAULT CURRENT_TIMESTAMP,
	CONSTRAINT `users_id` PRIMARY KEY(`id`),
	CONSTRAINT `users_email_unique` UNIQUE(`email`)
);
--> statement-breakpoint
CREATE INDEX `email_idx` ON `users` (`email`);