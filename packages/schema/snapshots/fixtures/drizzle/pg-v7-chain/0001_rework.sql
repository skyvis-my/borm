ALTER TABLE "posts" RENAME TO "articles";--> statement-breakpoint
ALTER TABLE "core"."users" RENAME COLUMN "login_count" TO "logins";--> statement-breakpoint
ALTER TABLE "core"."users" RENAME COLUMN "score_old" TO "score";--> statement-breakpoint
ALTER TABLE "articles" DROP CONSTRAINT "posts_title_len";--> statement-breakpoint
ALTER TABLE "articles" DROP CONSTRAINT "posts_author_id_users_id_fk";
--> statement-breakpoint
DROP INDEX "posts_published_idx";--> statement-breakpoint
ALTER TABLE "articles" ADD CONSTRAINT "articles_author_id_users_id_fk" FOREIGN KEY ("author_id") REFERENCES "core"."users"("id") ON DELETE set null ON UPDATE no action;--> statement-breakpoint
CREATE INDEX "posts_published_idx" ON "articles" USING btree ("published") WHERE "articles"."published" = true;--> statement-breakpoint
ALTER TABLE "articles" ADD CONSTRAINT "posts_title_len" CHECK (char_length("articles"."title") > 0);