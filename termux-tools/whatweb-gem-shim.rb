module Gem
  class Version
    include Comparable
    attr_reader :segments
    def initialize(v)
      @segments = v.to_s.split(".").map { |p| p[/\d+/].to_i }
    end
    def <=>(o)
      other = o.respond_to?(:segments) ? o.segments : o.to_s.split(".").map { |p| p[/\d+/].to_i }
      segments <=> other
    end
    def to_s; segments.join("."); end
  end
  module Deprecate
    def deprecate(*args); end
  end
end
