CREATE SCHEMA "core";
--> statement-breakpoint
CREATE SCHEMA "reporting";
--> statement-breakpoint
CREATE TYPE "core"."post_state" AS ENUM('draft', 'live', 'archived');--> statement-breakpoint
CREATE TYPE "user_role" AS ENUM('admin', 'moderator', 'member');--> statement-breakpoint
CREATE SEQUENCE "public"."tag_seq" INCREMENT BY 5 MINVALUE 1 MAXVALUE 9223372036854775807 START WITH 100 CACHE 3;--> statement-breakpoint
CREATE ROLE "analyst";--> statement-breakpoint
CREATE TABLE "orgs" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid(),
	"slug" varchar(64) NOT NULL,
	"created_at" timestamp with time zone DEFAULT now() NOT NULL,
	CONSTRAINT "orgs_slug_len" CHECK (char_length("slug") > 0)
);
--> statement-breakpoint
CREATE TABLE "core"."post_tags" (
	"post_id" integer,
	"tag_id" integer,
	CONSTRAINT "post_tags_pkey" PRIMARY KEY("post_id","tag_id")
);
--> statement-breakpoint
CREATE TABLE "articles" (
	"id" serial PRIMARY KEY,
	"title" text NOT NULL,
	"slug" text NOT NULL CONSTRAINT "posts_slug_key" UNIQUE,
	"author_id" uuid,
	"published" boolean DEFAULT false NOT NULL,
	"published_at" timestamp,
	"scheduled_for" timestamp,
	CONSTRAINT "posts_title_len" CHECK (char_length("title") > 0)
);
--> statement-breakpoint
CREATE TABLE "core"."users" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid(),
	"email" text NOT NULL CONSTRAINT "email_unique" UNIQUE NULLS NOT DISTINCT,
	"name" varchar(256),
	"org_id" uuid,
	"role" "user_role" DEFAULT 'member'::"user_role" NOT NULL,
	"state" "core"."post_state" DEFAULT 'draft'::"core"."post_state",
	"balance" numeric(10,2) DEFAULT '0.00' NOT NULL,
	"tags" text[] DEFAULT '{}'::text[] NOT NULL,
	"logins" bigint DEFAULT 0,
	"score" integer DEFAULT 1 NOT NULL,
	"updated_at" timestamp(3),
	"full_name" text GENERATED ALWAYS AS (coalesce(name, email)) STORED
);
--> statement-breakpoint
CREATE UNIQUE INDEX "orgs_slug_idx" ON "orgs" ("slug");--> statement-breakpoint
CREATE INDEX "posts_author_idx" ON "articles" ("author_id",lower("title"));--> statement-breakpoint
CREATE INDEX "posts_published_idx" ON "articles" ("published") WHERE "published" = true;--> statement-breakpoint
CREATE INDEX "users_name_trgm" ON "core"."users" (lower("name"));--> statement-breakpoint
CREATE UNIQUE INDEX "users_active_email" ON "core"."users" ("email") WHERE "role" = 'admin';--> statement-breakpoint
ALTER TABLE "articles" ADD CONSTRAINT "articles_author_id_users_id_fkey" FOREIGN KEY ("author_id") REFERENCES "core"."users"("id") ON DELETE SET NULL;--> statement-breakpoint
ALTER TABLE "core"."users" ADD CONSTRAINT "users_org_id_orgs_id_fkey" FOREIGN KEY ("org_id") REFERENCES "orgs"("id") ON DELETE CASCADE;--> statement-breakpoint
CREATE VIEW "core"."active_users" AS (select id from core.users);--> statement-breakpoint
CREATE MATERIALIZED VIEW "reporting"."user_stats" AS (select 1 as c);