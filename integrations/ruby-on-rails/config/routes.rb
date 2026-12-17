# frozen_string_literal: true

# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (integrations/ruby-on-rails/config/routes.rb)
#   Purpose   : Rails routes for the /ai gateway.
#   Data flow : DF-2, DF-6
#   Input     : -
#   Output    : route table
#   Used by   : Rails router
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
# Merge into the CMS's config/routes.rb.
Rails.application.routes.draw do
  scope "/ai", defaults: { format: :json } do
    post   "chat",                        to: "ai_chat#create",               as: :ai_chat
    post   "chat/stream",                 to: "ai_chat#stream",               as: :ai_chat_stream
    post   "chat/:request_id/cancel",     to: "ai_chat#cancel",               as: :ai_chat_cancel,
                                          constraints: { request_id: /[A-Za-z0-9\-]{8,64}/ }

    get    "conversations",               to: "ai_chat#conversations",        as: :ai_conversations
    post   "conversations",               to: "ai_chat#create_conversation"
    get    "conversations/:id",           to: "ai_chat#conversation",         as: :ai_conversation
    patch  "conversations/:id",           to: "ai_chat#update_conversation"
    delete "conversations/:id",           to: "ai_chat#destroy_conversation"
    post   "messages/:id/feedback",       to: "ai_chat#feedback",             as: :ai_message_feedback
    post   "pod-actions/:id/execute",     to: "ai_chat#execute_pod_action",   as: :ai_pod_action_execute
    get    "assistant/config",            to: "ai_chat#assistant_config",     as: :ai_assistant_config

    get    "report-templates",            to: "ai_reports#templates",         as: :ai_report_templates
    get    "reports",                     to: "ai_reports#index",             as: :ai_reports
    post   "reports",                     to: "ai_reports#create"
    get    "reports/:id",                 to: "ai_reports#show",              as: :ai_report
    post   "reports/:id/cancel",          to: "ai_reports#cancel",            as: :ai_report_cancel
    get    "reports/:id/files/:file_id/download", to: "ai_reports#download",  as: :ai_report_download,
                                          defaults: { format: nil }
    get    "reports/:id/files/:file_id/preview",  to: "ai_reports#preview",   as: :ai_report_preview,
                                          defaults: { format: nil }
  end
end
