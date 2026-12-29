ALTER TABLE "users" RENAME TO "customer";--> statement-breakpoint
ALTER TABLE "customer" RENAME COLUMN "full_name" TO "name";