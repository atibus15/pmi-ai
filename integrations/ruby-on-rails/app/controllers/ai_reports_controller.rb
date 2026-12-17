# frozen_string_literal: true

# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (integrations/ruby-on-rails/app/controllers/ai_reports_controller.rb)
#   Purpose   : Rails gateway for reports: list, create, status, cancel, authorized streamed
#               downloads and inline previews (PDF/HTML).
#   Data flow : DF-6 (gateway)
#   Input     : browser requests /ai/reports*
#   Output    : proxied JSON / files
#   Used by   : routes.rb
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
# Report status, creation and authorized downloads through the Rails gateway.
# The AI backend enforces report ownership; Rails adds its own session check and never exposes
# object-storage URLs - files are streamed through this controller.
class AiReportsController < ApplicationController
  before_action :authenticate_user!
  protect_from_forgery with: :exception

  UUID = /\A[0-9a-f\-]{36}\z/

  rescue_from PmijAiService::Error do |e|
    render json: (e.body.presence || { error: { message: "AI service error" } }), status: e.status
  end

  # GET /ai/reports
  def index
    _, body = ai.get("/api/v1/reports", params.permit(:limit, :offset, :status).to_h)
    render json: body
  end

  # GET /ai/report-templates
  def templates
    _, body = ai.get("/api/v1/report-templates")
    render json: body
  end

  # POST /ai/reports  (structured report form)
  def create
    spec = params.require(:report).permit(:report_type, :title, :period_start, :period_end, :sla_target,
                                          :compare_previous, site_ids: [], device_ids: [], formats: []).to_h
    _, body = ai.post("/api/v1/reports", spec)
    render json: body, status: :accepted
  end

  # GET /ai/reports/:id  (status + progress + file list, polled by the widget)
  def show
    _, body = ai.get("/api/v1/reports/#{id_param(:id)}")
    render json: body
  end

  # POST /ai/reports/:id/cancel
  def cancel
    _, body = ai.post("/api/v1/reports/#{id_param(:id)}/cancel")
    render json: body
  end

  # GET /ai/reports/:id/files/:file_id/download
  def download
    status, headers, data = ai.download("/api/v1/reports/#{id_param(:id)}/files/#{id_param(:file_id)}/download")
    return head(status == 404 ? :not_found : :bad_gateway) unless status == 200

    disposition = Array(headers["content-disposition"]).first.to_s
    filename = disposition[/filename="([^"]+)"/, 1] || "report"
    send_data data,
              filename: filename.gsub(/[^A-Za-z0-9._\-]/, "_"),
              type: Array(headers["content-type"]).first || "application/octet-stream",
              disposition: "attachment"
  end

  PREVIEW_TYPES = { "application/pdf" => "frame-ancestors 'self'",
                    "text/html" => "sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'; " \
                                   "style-src 'unsafe-inline'; img-src data:; frame-ancestors 'self'" }.freeze

  # GET /ai/reports/:id/files/:file_id/preview  (PDF/HTML shown inline in the widget's preview pane;
  # the session cookie authenticates the iframe, the AI backend re-checks report ownership)
  def preview
    status, headers, data = ai.download("/api/v1/reports/#{id_param(:id)}/files/#{id_param(:file_id)}/preview")
    return head(:not_found) if status == 404
    return head(:bad_request) if status == 400
    return head(:bad_gateway) unless status == 200

    type = Array(headers["content-type"]).first.to_s.split(";").first.to_s.strip
    csp = PREVIEW_TYPES[type]
    return head(:bad_gateway) unless csp

    response.headers["Content-Security-Policy"] = csp
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "private, no-store"
    send_data data, type: type, disposition: "inline"
  end

  private

  def ai
    @ai ||= PmijAiService.new(current_user, request_id: request.request_id.to_s.delete("-"))
  end

  def id_param(key)
    value = params.require(key).to_s
    raise ActionController::BadRequest, "invalid id" unless value.match?(UUID)

    value
  end
end
