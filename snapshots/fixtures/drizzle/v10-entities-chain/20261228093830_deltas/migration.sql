ALTER TABLE "articles" ADD COLUMN "code" varchar(8);--> statement-breakpoint
ALTER TABLE "articles" ALTER COLUMN "view_count" SET DEFAULT 7;--> statement-breakpoint
CREATE INDEX "posts_view_count_idx" ON "articles" ("view_count");