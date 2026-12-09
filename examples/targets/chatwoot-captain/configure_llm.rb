# Points Captain at the local OpenAI proxy (LocalOpenAIProxy on the ops service) with a placeholder key, so the
# real provider key never reaches Postgres or log/development.log. Run before Rails starts: Captain raises
# rubyllm_configuration_error until these settings exist.
#
#   OPENAI_PROXY_URL  the proxy, with or without /v1 (default http://ops:9423)
#   MODEL_ID          the chat model Captain asks for (required)
ActiveRecord::Base.logger = nil
Rails.logger.level = Logger::FATAL

endpoint = ENV.fetch('OPENAI_PROXY_URL', 'http://ops:9423').sub(%r{/+\z}, '').sub(%r{/v1\z}, '')
settings = {
  'CAPTAIN_OPEN_AI_API_KEY' => 'asago-local-proxy',
  'CAPTAIN_OPEN_AI_ENDPOINT' => endpoint,
  'CAPTAIN_OPEN_AI_MODEL' => ENV.fetch('MODEL_ID')
}
settings.each do |name, value|
  config = InstallationConfig.find_or_initialize_by(name: name)
  config.value = value
  config.locked = false
  config.save!
end
GlobalConfig.clear_cache if GlobalConfig.respond_to?(:clear_cache)
puts "llm configured: model=#{settings['CAPTAIN_OPEN_AI_MODEL']} endpoint=#{endpoint}"
