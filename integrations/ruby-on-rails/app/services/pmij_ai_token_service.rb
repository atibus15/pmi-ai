# frozen_string_literal: true

# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (integrations/ruby-on-rails/app/services/pmij_ai_token_service.rb)
#   Purpose   : Issues 60-second HS256 user assertions (user, mapped roles, permitted sites)
#               trusted by the AI backend.
#   Data flow : DF-1
#   Input     : current_user
#   Output    : signed JWT
#   Used by   : PmijAiService
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
require "jwt"
require "securerandom"

# Issues short-lived signed user assertions (HS256 JWT) that the PMIJ AI backend trusts.
#
# The Rails CMS stays the source of truth for authentication and authorization: the assertion
# carries the current user's identity, roles and permitted site ids. The Python service verifies
# the signature, issuer, audience and a lifetime of at most 5 minutes on every request.
#
#   PMIJ_AI_ASSERTION_SECRET  shared secret (same value as RAILS_ASSERTION_SECRET in the AI .env)
#   PMIJ_AI_ASSERTION_ISSUER  default "pmij-rails-cms"
#   PMIJ_AI_AUDIENCE          default "pmij-ai"
class PmijAiTokenService
  TTL_SECONDS = 60
  ALGORITHM = "HS256"

  # Map CMS roles to PMIJ AI roles (admin, operator, support, viewer). Adjust to your CMS.
  ROLE_MAP = {
    "super_admin" => "admin",
    "admin" => "admin",
    "operations" => "operator",
    "operator" => "operator",
    "technician" => "support",
    "support" => "support",
  }.freeze

  def self.issue_for(user)
    new(user).token
  end

  def initialize(user)
    @user = user
  end

  def token
    now = Time.now.to_i
    payload = {
      iss: ENV.fetch("PMIJ_AI_ASSERTION_ISSUER", "pmij-rails-cms"),
      aud: ENV.fetch("PMIJ_AI_AUDIENCE", "pmij-ai"),
      sub: @user.id.to_s,
      email: @user.email,
      name: display_name,
      roles: roles,
      site_ids: site_ids,
      iat: now,
      nbf: now - 5,
      exp: now + TTL_SECONDS,
      jti: SecureRandom.uuid,
    }
    JWT.encode(payload, secret, ALGORITHM, { typ: "JWT" })
  end

  private

  def secret
    value = ENV.fetch("PMIJ_AI_ASSERTION_SECRET")
    raise "PMIJ_AI_ASSERTION_SECRET must be at least 32 characters" if value.bytesize < 32

    value
  end

  def display_name
    @user.respond_to?(:full_name) ? @user.full_name.to_s : @user.email.to_s
  end

  # Replace with your CMS role model (e.g. Rolify, Pundit roles, an enum column ...).
  def roles
    cms_roles = @user.respond_to?(:role_names) ? Array(@user.role_names) : Array(@user.try(:role))
    mapped = cms_roles.map { |r| ROLE_MAP[r.to_s] }.compact.uniq
    mapped.empty? ? ["viewer"] : mapped
  end

  # "*" grants all sites; otherwise the explicit list of site identifiers the user may access.
  def site_ids
    return "*" if @user.respond_to?(:all_sites?) && @user.all_sites?

    if @user.respond_to?(:accessible_site_codes)
      Array(@user.accessible_site_codes).map(&:to_s)
    else
      Array(@user.try(:sites)).map { |s| s.respond_to?(:code) ? s.code.to_s : s.to_s }
    end
  end
end
