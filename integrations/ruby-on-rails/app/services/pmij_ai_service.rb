# frozen_string_literal: true

# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (integrations/ruby-on-rails/app/services/pmij_ai_service.rb)
#   Purpose   : Server-side HTTP client to the AI API with path allowlist, assertion header, JSON,
#               SSE streaming and downloads.
#   Data flow : DF-1, DF-2, DF-6
#   Input     : controller calls
#   Output    : AI API responses / streamed chunks
#   Used by   : AiChatController, AiReportsController
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
require "net/http"
require "json"
require "uri"

# Server-side client for the PMIJ AI backend. Only this service talks to Python; the browser only
# ever calls the Rails gateway (/ai/...). No Python or LLM credentials reach the browser.
#
#   PMIJ_AI_URL   internal base URL of the AI API, e.g. http://pmij-ai-api:8000 (or https://ai.internal)
class PmijAiService
  class Error < StandardError
    attr_reader :status, :body

    def initialize(status, body)
      @status = status
      @body = body
      super("PMIJ AI request failed (#{status})")
    end
  end

  # Only these API paths may be proxied (defence against path manipulation).
  ALLOWED_PATHS = [
    %r{\A/api/v1/chat\z},
    %r{\A/api/v1/chat/stream\z},
    %r{\A/api/v1/chat/[A-Za-z0-9\-]{8,64}/cancel\z},
    %r{\A/api/v1/conversations(/[0-9a-f\-]{36})?\z},
    %r{\A/api/v1/messages/[0-9a-f\-]{36}/feedback\z},
    %r{\A/api/v1/pod-actions/[0-9a-f\-]{36}/execute\z},
    %r{\A/api/v1/assistant/config\z},
    %r{\A/api/v1/report-templates\z},
    %r{\A/api/v1/reports(/[0-9a-f\-]{36})?\z},
    %r{\A/api/v1/reports/[0-9a-f\-]{36}/(cancel|retry)\z},
    %r{\A/api/v1/reports/[0-9a-f\-]{36}/files/[0-9a-f\-]{36}/download\z},
    %r{\A/api/v1/reports/[0-9a-f\-]{36}/files/[0-9a-f\-]{36}/preview\z},
  ].freeze

  OPEN_TIMEOUT = 5
  READ_TIMEOUT = 120
  STREAM_READ_TIMEOUT = 600

  def initialize(user, request_id: nil)
    @user = user
    @request_id = request_id
    @base = URI(ENV.fetch("PMIJ_AI_URL"))
  end

  def get(path, query = nil)
    request(Net::HTTP::Get, path, query: query)
  end

  def post(path, body = {})
    request(Net::HTTP::Post, path, body: body)
  end

  def patch(path, body = {})
    request(Net::HTTP::Patch, path, body: body)
  end

  def delete(path)
    request(Net::HTTP::Delete, path)
  end

  # Raw response (used for report downloads): returns [status, headers, body_bytes].
  def download(path)
    uri = build_uri(path)
    http(uri).start do |conn|
      res = conn.request(build(Net::HTTP::Get, uri))
      [res.code.to_i, res.to_hash, res.body]
    end
  end

  # Streams Server-Sent Events from the AI backend, yielding raw chunks as they arrive.
  def stream(path, body)
    uri = build_uri(path)
    req = build(Net::HTTP::Post, uri, body: body)
    req["Accept"] = "text/event-stream"
    http(uri, read_timeout: STREAM_READ_TIMEOUT).start do |conn|
      conn.request(req) do |res|
        unless res.code.to_i == 200
          raise Error.new(res.code.to_i, safe_json(res.read_body))
        end

        res.read_body { |chunk| yield chunk }
      end
    end
  end

  private

  def request(klass, path, query: nil, body: nil)
    uri = build_uri(path, query)
    res = http(uri).start { |conn| conn.request(build(klass, uri, body: body)) }
    status = res.code.to_i
    parsed = res.body.to_s.empty? ? nil : safe_json(res.body)
    raise Error.new(status, parsed) if status >= 400

    [status, parsed]
  end

  def build_uri(path, query = nil)
    raise ArgumentError, "path not allowed: #{path}" unless ALLOWED_PATHS.any? { |re| re.match?(path) }

    uri = @base.dup
    uri.path = path
    uri.query = URI.encode_www_form(query) if query.present?
    uri
  end

  def build(klass, uri, body: nil)
    req = klass.new(uri)
    req["Authorization"] = "Bearer #{PmijAiTokenService.issue_for(@user)}"
    req["Accept"] ||= "application/json"
    req["X-Request-ID"] = @request_id if @request_id.present?
    if body
      req["Content-Type"] = "application/json"
      req.body = body.to_json
    end
    req
  end

  def http(uri, read_timeout: READ_TIMEOUT)
    h = Net::HTTP.new(uri.host, uri.port)
    h.use_ssl = uri.scheme == "https"
    h.open_timeout = OPEN_TIMEOUT
    h.read_timeout = read_timeout
    h
  end

  def safe_json(text)
    JSON.parse(text.to_s)
  rescue JSON::ParserError
    { "error" => { "message" => "Invalid response from AI service" } }
  end
end
