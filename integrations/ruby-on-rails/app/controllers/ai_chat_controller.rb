# frozen_string_literal: true

# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (integrations/ruby-on-rails/app/controllers/ai_chat_controller.rb)
#   Purpose   : Rails gateway for chat: session auth, CSRF, CMS-side context authorization, JSON
#               and SSE forwarding, conversations, feedback, config.
#   Data flow : DF-2 (gateway), DF-1
#   Input     : browser requests /ai/*
#   Output    : proxied JSON / SSE
#   Used by   : routes.rb
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
# Secure gateway between the browser widget and the PMIJ AI backend.
#
# * Uses the CMS's existing session authentication (`authenticate_user!` / `current_user`).
# * CSRF: the widget sends the Rails token in X-CSRF-Token (read from <meta name="csrf-token">);
#   `protect_from_forgery with: :exception` validates it for every non-GET request.
# * Page context (device/site/incident) is checked against the CMS's own authorization before
#   forwarding; the AI backend re-validates it against the permitted site ids in the assertion.
# * SSE responses are streamed with ActionController::Live (no buffering).
class AiChatController < ApplicationController
  include ActionController::Live

  before_action :authenticate_user!
  protect_from_forgery with: :exception

  rescue_from PmijAiService::Error do |e|
    render json: (e.body.presence || { error: { message: "AI service error" } }), status: e.status
  end
  rescue_from ArgumentError, with: -> { render json: { error: { message: "Invalid request" } }, status: :bad_request }

  # POST /ai/chat
  def create
    _, body = ai.post("/api/v1/chat", chat_payload)
    render json: body
  end

  # POST /ai/chat/stream  (Server-Sent Events)
  def stream
    payload = chat_payload # validate before switching to streaming mode
    response.headers["Content-Type"] = "text/event-stream"
    response.headers["Cache-Control"] = "no-cache, no-transform"
    response.headers["X-Accel-Buffering"] = "no"        # NGINX: do not buffer
    response.headers["Last-Modified"] = Time.now.httpdate # Rack::ETag would otherwise buffer the body
    ai.stream("/api/v1/chat/stream", payload) { |chunk| response.stream.write(chunk) }
  rescue PmijAiService::Error => e
    message = e.body.is_a?(Hash) ? e.body.dig("error", "message") : nil
    response.stream.write("event: error\ndata: #{{ code: e.status, message: message || 'AI service error' }.to_json}\n\n")
    response.stream.write("event: done\ndata: #{{ status: 'error' }.to_json}\n\n")
  rescue ActionController::Live::ClientDisconnected, IOError
    # Browser went away; the AI backend cancels generation when the upstream connection closes.
  ensure
    response.stream.close
  end

  # POST /ai/chat/:request_id/cancel
  def cancel
    _, body = ai.post("/api/v1/chat/#{params.require(:request_id)}/cancel")
    render json: body
  end

  # GET /ai/conversations
  def conversations
    _, body = ai.get("/api/v1/conversations", params.permit(:limit, :offset, :q).to_h)
    render json: body
  end

  # GET /ai/conversations/:id
  def conversation
    _, body = ai.get("/api/v1/conversations/#{uuid(:id)}")
    render json: body
  end

  # POST /ai/conversations
  def create_conversation
    _, body = ai.post("/api/v1/conversations", { title: params[:title], context: page_context }.compact)
    render json: body, status: :created
  end

  # PATCH /ai/conversations/:id
  def update_conversation
    _, body = ai.patch("/api/v1/conversations/#{uuid(:id)}", params.permit(:title, :is_archived).to_h)
    render json: body
  end

  # DELETE /ai/conversations/:id
  def destroy_conversation
    ai.delete("/api/v1/conversations/#{uuid(:id)}")
    head :no_content
  end

  # POST /ai/messages/:id/feedback
  def feedback
    _, body = ai.post("/api/v1/messages/#{uuid(:id)}/feedback", params.permit(:rating, :comment).to_h)
    render json: body, status: :created
  end

  # POST /ai/pod-actions/:id/execute  (Pod action button, after the user confirmed it in the widget)
  # Only {confirm: true} and, for a button covering several Pods, the ticked Pods are forwarded: the
  # function and the offered Pods come from the stored action in the AI service, which rejects Pods
  # the action was not offered for and enforces the pod:control permission and conversation ownership.
  POD_IDS = %w[1A 1B 2A 2B 3A 3B].freeze

  def execute_pod_action
    payload = { confirm: params[:confirm] == true }
    if params.key?(:pods)
      pods = Array(params[:pods]).map(&:to_s)
      return render(json: { error: { message: "Invalid Pods" } }, status: :unprocessable_entity) \
        if pods.empty? || pods.size > POD_IDS.size || !(pods - POD_IDS).empty?
      payload[:pods] = pods.uniq
    end
    status, body = ai.post("/api/v1/pod-actions/#{uuid(:id)}/execute", payload)
    render json: body, status: status
  end

  # GET /ai/assistant/config
  def assistant_config
    _, body = ai.get("/api/v1/assistant/config")
    render json: body
  end

  private

  def ai
    @ai ||= PmijAiService.new(current_user, request_id: request.request_id.to_s.delete("-"))
  end

  def uuid(key)
    value = params.require(key).to_s
    raise ArgumentError, "invalid id" unless value.match?(/\A[0-9a-f\-]{36}\z/)

    value
  end

  def chat_payload
    message = params.require(:message).to_s
    raise ArgumentError, "message too long" if message.length > 8000

    {
      message: message,
      conversation_id: params[:conversation_id].presence,
      request_id: params[:request_id].to_s.match?(/\A[A-Za-z0-9\-]{8,64}\z/) ? params[:request_id] : nil,
      context: page_context,
    }.compact
  end

  # Only forward context the current user is allowed to see in the CMS itself.
  def page_context
    raw = params.fetch(:context, {}).permit(:page, :device_id, :site_id, :incident_id).to_h.symbolize_keys
    ctx = {}
    ctx[:page] = raw[:page].to_s.first(120) if raw[:page].present?
    { device_id: :can_view_device?, site_id: :can_view_site?, incident_id: :can_view_incident? }.each do |key, check|
      value = raw[key].to_s
      next if value.blank?
      raise ArgumentError, "invalid #{key}" unless value.match?(/\A[A-Za-z0-9_.:\-]{1,64}\z/)

      # Replace these hooks with your CMS authorization (Pundit, CanCanCan, scopes ...).
      allowed = current_user.respond_to?(check) ? current_user.public_send(check, value) : true
      raise ActionController::BadRequest, "context not permitted" unless allowed

      ctx[key] = value
    end
    ctx.presence
  end
end
